# Dependências embutidas do dashboard

## chart.umd.min.js

- **Projeto:** Chart.js
- **Versão:** 4.4.0
- **Origem:** <https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js>
  (mesmo arquivo publicado em <https://www.npmjs.com/package/chart.js/v/4.4.0>)
- **Licença:** MIT — Copyright (c) 2014-2024 Chart.js Contributors
  (<https://github.com/chartjs/Chart.js/blob/v4.4.0/LICENSE.md>)
- **Tamanho:** ~205 KB (bundle UMD com o banner de licença preservado)

O arquivo é versionado no repositório de propósito: o dashboard é servido em
`/` e carrega o gráfico de `/vendor/chart.umd.min.js`, então a página funciona
sem internet, em rede isolada e dentro do executável (PyInstaller) sem
depender de CDN.

Para atualizar: baixe a nova versão `dist/chart.umd.min.js`, substitua o
arquivo, ajuste a versão aqui e no `<script src>` da rota `/vendor/...` do
`server.py` nada muda (o nome do arquivo é fixo).
