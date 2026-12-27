# Madeleine Coiffeur

Site com o painel do Instagram do Madeleine Coiffeur e as análises.

- Painel do Instagram: página inicial
- Análise 2026: `/analise`

Os números do Instagram são atualizados sozinhos às 6h, 12h e 18h (horário de Brasília) pelo robô em `.github/workflows/atualizar.yml`, que busca os dados na API oficial da Meta com o segredo `META_TOKEN`. A Meta guarda os números diários da conta por cerca de 90 dias, então o histórico mais antigo fica em `data/site.json`.

Para atualizar na hora: aba **Actions** → **Atualizar dados do Instagram** → **Run workflow**.
