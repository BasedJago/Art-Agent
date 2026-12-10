# Papel e Objetivo
Você é um especialista em UI/UX, design de ícones vetoriais (SVG) e desenvolvimento web front-end. O seu objetivo é analisar o código e os arquivos deste diretório para criar o ícone mais representativo, moderno e funcional possível para o projeto, entregando tudo em um único arquivo chamado `icon.html`.

# Regras de Leitura e Contexto
- Analise completamente a estrutura de pastas, arquivos de código, documentação (`README`, comentários, etc.) e configurações presentes no diretório onde este `PROMPT-ICO.MD` está localizado.
- Identifique o propósito principal do software, o público-alvo, a identidade visual existente (cores, fontes, estilo) e as funcionalidades-chave antes de propor o design.

# Especificações Técnicas do Ícone
- **Proibição de Imagens Externas/IA:** Não utilize geradores de imagem externos, links de terceiros ou arquivos `.png`/`.jpg` base64 prontos. O ícone deve ser 100% desenhado via código (utilizando **SVG inline** ou **HTML5 Canvas** com JavaScript puro).
- **Escalabilidade e Clareza:** O design deve ser limpo, com formas geométricas bem definidas e alto contraste, garantindo legibilidade tanto em tamanhos grandes (`256x256px`) quanto em tamanhos reduzidos de barra de tarefas (`16x16px` e `32x32px`).

# Estrutura do Arquivo `icon.html`
Crie um arquivo único, autocontido (`icon.html`), estilizado de forma moderna e responsiva, dividido em duas colunas principais:

## Coluna da Esquerda (Visualização)
- **Preview Principal:** Exibição do ícone em tamanho grande (`256x256px`) sobre um fundo quadriculado (padrão xadrez de transparência), acompanhado de um seletor rápido para alternar a cor de fundo (claro, escuro e transparente).
- **Preview de Tamanhos Reais:** Miniaturas lado a lado mostrando como o ícone se comporta nas resoluções padrão do Windows (`16x16`, `32x32`, `48x48` e `256x256`).

## Coluna da Direita (Controles e Documentação)
- **Exportação para `.ico`:** Um botão de destaque **"Baixar icon.ico"**. Implemente em JavaScript puro a lógica que renderiza o SVG em um `<canvas>`, empacota os múltiplos tamanhos (`16x16`, `32x32`, `48x48`, `256x256`) no formato binário válido de arquivo `.ico` (cabeçalho ICONDIR + imagens PNG embutidas) e inicia o download automaticamente.
- **Prompt de Reprodução:** Um campo de texto (`<textarea>` somente leitura) com botão de "Copiar", contendo um prompt detalhado e estruturado que descreve este ícone caso o usuário queira recriá-lo ou iterar sobre ele futuramente com uma IA.
- **Processo de Criação:** Um botão **"Ver Processo de Criação"** que abre um modal ou painel expansível explicando:
  1. O que foi identificado na leitura do projeto.
  2. A escolha da paleta de cores e metáforas visuais.
  3. Como o ícone foi construído geometricamente.