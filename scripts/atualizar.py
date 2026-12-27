"""Atualiza os dados do painel da Madeleine Coiffeur a partir da API oficial da Meta.

Roda no GitHub Actions (veja .github/workflows/atualizar.yml). Precisa do segredo
META_TOKEN: token de um usuário do sistema do portfólio da Madeleine, com as permissões
instagram_basic, instagram_manage_insights, pages_read_engagement, pages_show_list e ads_read.
Grava data/site.json, as miniaturas em assets/thumbs/ e assets/thumbs.js.

A Meta só guarda os números diários da conta por cerca de 90 dias. Por isso o histórico
fica em data/site.json: cada rodada busca os dias que faltam e junta com o que já existe.
Se uma consulta falhar, os dados anteriores dela são mantidos.
"""
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GRAPH = 'https://graph.facebook.com/v27.0'
IG = '17841401334230577'          # Instagram @madeleinecoiffeur
ADS = '2109889396167857'          # Conta de anúncios CA Madeleine Coiffeur
FB_PAGE = '2076420892601383'      # Página do Facebook (reserva para a foto de perfil)
TOKEN = os.environ.get('META_TOKEN', '').strip()

META_TZ = ZoneInfo('America/Los_Angeles')  # a Meta fecha o dia no horário do Pacífico
MAX_BACK = 89                              # dias que a Meta guarda dos números da conta
RECHECK = 4                                # refaz os últimos dias: a Meta corrige números por até 48h
DAILY = ['views', 'total_interactions', 'likes', 'saves', 'shares', 'comments']


class MetaError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def get(url, timeout=60):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def graph(path, **params):
    """Uma chamada à API. O erro nunca inclui o endereço, que leva o token."""
    url = f'{GRAPH}/{path}?' + urllib.parse.urlencode({**params, 'access_token': TOKEN})
    try:
        return json.loads(get(url))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get('error', {})
        except ValueError:
            err = {}
        raise MetaError(f"{err.get('message', 'HTTP ' + str(e.code))} (código {err.get('code', e.code)})", err.get('code')) from None


def pages(path, **params):
    after = None
    while True:
        body = graph(path, **params, **({'after': after} if after else {}))
        yield from body.get('data', [])
        paging = body.get('paging', {})
        after = paging.get('cursors', {}).get('after')
        if not after or not paging.get('next'):
            return


def midnight(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=META_TZ).timestamp())


def yesterday():
    return datetime.now(META_TZ).date() - timedelta(days=1)


def day_of(row):
    return str(row['date'])[:10]


def totals(body):
    """{métrica: valor} de uma resposta de insights, seja total_value ou values."""
    out = {}
    for m in body.get('data', []):
        if 'total_value' in m:
            tv = m['total_value']
            parts = [r.get('value') or 0 for b in tv.get('breakdowns', []) for r in b.get('results', [])]
            out[m['name']] = tv['value'] if tv.get('value') is not None else sum(parts)
        elif m.get('values'):
            out[m['name']] = m['values'][0].get('value')
    return out


def profile(site):
    fields = ['username', 'name', 'biography', 'website', 'followers_count', 'follows_count', 'media_count']
    p = graph(IG, fields=','.join(fields + ['profile_picture_url']))
    site['avatar_url'] = p.get('profile_picture_url')
    return [{**{f: p.get(f) for f in fields}, 'data_fetched_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')}]


def daily(site):
    old = {day_of(r): r for r in site.get('daily', [])}
    last = yesterday()
    start = last - timedelta(days=MAX_BACK)
    if old:
        start = max(start, min(last, date.fromisoformat(max(old))) - timedelta(days=RECHECK - 1))
    day = start
    while day <= last:
        key = day.isoformat()
        span = {'period': 'day', 'metric_type': 'total_value', 'since': midnight(day), 'until': midnight(day + timedelta(days=1))}
        got = totals(graph(f'{IG}/insights', metric=','.join(DAILY), **span))
        moves = totals(graph(f'{IG}/insights', metric='follows_and_unfollows', breakdown='follow_type', **span))
        prev = old.get(key, {})
        row = {'date': key, **{m: got.get(m, prev.get(m, 0)) for m in DAILY}}
        row['follows_and_unfollows'] = moves.get('follows_and_unfollows', prev.get('follows_and_unfollows', 0))
        if prev and prev != row:
            print('  mudou', key, {k: (prev.get(k), v) for k, v in row.items() if prev.get(k) != v})
        old[key] = row
        day += timedelta(days=1)
    return [old[k] for k in sorted(old)]


def followers_daily(site):
    """Novos seguidores e alcance por dia. A Meta só informa os últimos 30 dias."""
    rows = {day_of(r): dict(r) for r in site.get('followers_daily', [])}
    last = yesterday()
    span = {'period': 'day', 'metric_type': 'time_series', 'since': midnight(last - timedelta(days=28)), 'until': midnight(last + timedelta(days=1))}
    for metric, field in (('follower_count', 'follower_count_1d'), ('reach', 'reach')):
        for m in graph(f'{IG}/insights', metric=metric, **span).get('data', []):
            for v in m.get('values', []):
                end = datetime.strptime(v['end_time'], '%Y-%m-%dT%H:%M:%S%z').astimezone(META_TZ)
                key = (end.date() - timedelta(days=1)).isoformat()
                row = rows.setdefault(key, {'date': key, 'follower_count_1d': 0, 'reach': 0})
                row[field] = v.get('value') or 0
    # O painel soma esta lista desde o primeiro dia, então ela não pode ter buracos.
    keep, days = [], sorted(rows, reverse=True)
    for k in days:
        if keep and date.fromisoformat(keep[-1]) - date.fromisoformat(k) != timedelta(days=1):
            break
        keep.append(k)
    return [rows[k] for k in reversed(keep)]


def media(site):
    old = {str(m['media_id']): m for m in site.get('media', [])}
    limit = datetime.now(timezone.utc) - timedelta(days=730)
    rows = {}
    fields = 'id,timestamp,media_type,media_product_type,permalink,caption,like_count,comments_count,thumbnail_url,media_url'
    for m in pages(f'{IG}/media', fields=fields, limit=50):
        if datetime.strptime(m['timestamp'], '%Y-%m-%dT%H:%M:%S%z') < limit:
            break
        prev = old.get(m['id'], {})
        kind = m.get('media_product_type')
        metrics = ['reach', 'total_interactions', 'saved', 'shares', 'views'] + (['follows'] if kind == 'FEED' else [])
        try:
            ins = totals(graph(f"{m['id']}/insights", metric=','.join(metrics)))
        except MetaError as e:
            if e.code == 190:
                raise
            ins = {}
            print('  sem números novos da publicação', m['id'], e)
        rows[m['id']] = {
            'timestamp': m['timestamp'], 'media_id': m['id'],
            'media_type': 'REELS' if kind == 'REELS' else m.get('media_type'),
            'media_permalink': m.get('permalink'), 'media_caption': m.get('caption'),
            'media_reach': ins.get('reach', prev.get('media_reach')),
            'media_engagement': ins.get('total_interactions', prev.get('media_engagement')),
            'media_like_count': m.get('like_count', prev.get('media_like_count')),
            'media_saved': ins.get('saved', prev.get('media_saved')),
            'media_shares': ins.get('shares', prev.get('media_shares')),
            'media_comments_count': m.get('comments_count', prev.get('media_comments_count')),
            'media_views': ins.get('views', prev.get('media_views')),
            'media_follows': ins.get('follows', prev.get('media_follows')),
            'media_thumbnail_url': m.get('thumbnail_url'), 'media_url': m.get('media_url'),
        }
    if not rows:
        raise MetaError('a lista de publicações veio vazia')
    # Publicações com mais de 2 anos saem da consulta, mas continuam no histórico.
    first = min(datetime.strptime(r['timestamp'], '%Y-%m-%dT%H:%M:%S%z') for r in rows.values())
    for i, m in old.items():
        if i not in rows and datetime.strptime(m['timestamp'], '%Y-%m-%dT%H:%M:%S%z') < min(first, limit):
            rows[i] = m
    return sorted(rows.values(), key=lambda r: r['timestamp'])


def demographics(breakdown, name, size):
    def fetch(site):
        q = {'metric': 'follower_demographics', 'period': 'lifetime', 'metric_type': 'total_value', 'breakdown': breakdown}
        try:
            body = graph(f'{IG}/insights', timeframe='this_month', **q)
        except MetaError as e:
            if e.code == 190:
                raise
            body = graph(f'{IG}/insights', **q)
        rows = [{name: r['dimension_values'][0], size: r['value']}
                for m in body.get('data', []) for b in m.get('total_value', {}).get('breakdowns', []) for r in b.get('results', [])]
        if not rows:
            raise MetaError('veio vazio')
        return sorted(rows, key=lambda r: r[name]) if breakdown != 'city' else rows
    return fetch


def ads_media(site):
    today = datetime.now(timezone.utc).date()
    span = json.dumps({'since': (today - timedelta(days=729)).isoformat(), 'until': today.isoformat()})
    fields = ('name,campaign{name},adset{name},creative{effective_instagram_media_id,source_instagram_media_id},'
              f'insights.time_range({span}){{spend}}')
    rows = []
    for a in pages(f'act_{ADS}/ads', fields=fields, limit=100):
        spend = sum(float(i.get('spend') or 0) for i in a.get('insights', {}).get('data', []))
        if not spend:
            continue
        c = a.get('creative', {})
        rows.append({'campaign': a.get('campaign', {}).get('name'), 'adset_name': a.get('adset', {}).get('name'), 'ad_name': a.get('name'),
                     'effective_instagram_media_id': c.get('effective_instagram_media_id'),
                     'source_instagram_media_id': c.get('source_instagram_media_id'), 'spend': round(spend, 2)})
    return rows


QUERIES = {
    'profile': profile,
    'followers_daily': followers_daily,
    'daily': daily,
    'media': media,
    'gender': demographics('gender', 'audience_gender_name', 'audience_gender_size'),
    'age': demographics('age', 'audience_age_name', 'audience_age_size'),
    'cities': demographics('city', 'city', 'audience_city_size'),
    'ads_media': ads_media,
}


def save_thumb(url, path):
    im = Image.open(io.BytesIO(get(url))).convert('RGB')
    w, h = im.size
    s = max(200 / w, 250 / h)
    im = im.resize((round(w * s), round(h * s)))
    l, t = (im.width - 200) // 2, (im.height - 250) // 2
    im.crop((l, t, l + 200, t + 250)).save(path, 'JPEG', quality=70)


def save_avatar(url):
    im = Image.open(io.BytesIO(get(url))).convert('RGB')
    s = min(im.size)
    im.crop(((im.width - s) // 2, (im.height - s) // 2, (im.width + s) // 2, (im.height + s) // 2)).resize((240, 240)).save(os.path.join(ROOT, 'assets', 'avatar.jpg'), 'JPEG', quality=85)


def main():
    if not TOKEN:
        sys.exit('Falta o segredo META_TOKEN no GitHub.')
    site_path = os.path.join(ROOT, 'data', 'site.json')
    site = json.load(open(site_path, encoding='utf-8')) if os.path.exists(site_path) else {}
    failed = []
    for name, fetch in QUERIES.items():
        try:
            site[name] = fetch(site)
            print(f'{name}: {len(site[name])} linhas')
        except Exception as e:  # keep the previous rows for this source
            failed.append(name)
            print(f'::warning::{name}: falhou ({e}); mantendo os dados anteriores')
            if getattr(e, 'code', None) == 190:
                sys.exit('A Meta recusou o token. Gere um novo e troque o segredo META_TOKEN no GitHub.')
    if len(failed) == len(QUERIES):
        sys.exit('Nenhuma consulta funcionou. Confira o token da Meta.')

    # Thumbnails: download only posts that don't have one yet.
    thumbs_dir = os.path.join(ROOT, 'assets', 'thumbs')
    os.makedirs(thumbs_dir, exist_ok=True)
    for m in site.get('media', []):
        path = os.path.join(thumbs_dir, str(m['media_id']) + '.jpg')
        thumb, full = m.pop('media_thumbnail_url', None), m.pop('media_url', None)
        if (thumb or full) and not os.path.exists(path):
            try:
                save_thumb(thumb or full, path)
            except Exception as e:
                print('miniatura falhou', m['media_id'], type(e).__name__)
    have = {f[:-4] for f in os.listdir(thumbs_dir) if f.endswith('.jpg')}
    thumbs = {i: 'assets/thumbs/' + i + '.jpg' for i in sorted(have)}
    open(os.path.join(ROOT, 'assets', 'thumbs.js'), 'w', encoding='utf-8').write('window.DVM_THUMBS=' + json.dumps(thumbs) + ';\n')

    try:
        save_avatar(site.pop('avatar_url', None) or f'https://graph.facebook.com/{FB_PAGE}/picture?type=large')
    except Exception as e:
        print('foto de perfil falhou', type(e).__name__)

    json.dump(site, open(site_path, 'w', encoding='utf-8'), ensure_ascii=False)
    print('pronto')


if __name__ == '__main__':
    main()
