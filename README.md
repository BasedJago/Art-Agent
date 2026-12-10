# Art Agent

Assistente local com interface web responsiva e API OpenAI compatível.

> ☕ **O Art foi feito com muito café e carinho.** Se ele te ajudar no dia a dia, um PIX de
> qualquer valor é um ótimo jeito de incentivar o projeto a continuar evoluindo — sem
> obrigação nenhuma, claro.
>
> **Chave PIX:** `iagosoares1908@gmail.com`

## Executar

Requer Python 3.10+. Na pasta do projeto, dê duplo clique em **`executar.cmd`** (usa o
Python 3.13 automaticamente) ou rode:

```bash
python main.py
```

> **Playwright/Chromium:** o `data/vendor` pode ter sido instalado com outro Python. O app
> detecta isso e, se o Playwright da pasta `data/vendor` não carregar, usa o Playwright do
> Python em execução — o Chromium continua funcionando nos dois casos. Para a janela
> visível, é preciso o Chromium completo (nesta instalação há só o headless shell).

Abre em webview quando `pywebview` estiver instalado; caso contrário abre no navegador padrão. A API usa a porta `8765` e a interface a `8766`, escutando em `0.0.0.0` — ou seja, o Art fica acessível pela rede local. O terminal mostra os endereços e o código de acesso ao iniciar.

Configure provedor, URL, chave e modelo em **Configurações > IA**. `data/config.ini`, `data/data.db` e `data/prompts.json` ficam junto ao programa. No empacotamento para exe, defina `ART_AGENT_DATA` para armazenar os dados ao lado do executável; prompts existentes são preservados e chaves novas são adicionadas sem sobrescrever as suas.

## Conversas

No topo central da aba **Conversar** há a barra de conversas: um seletor com todas as
conversas existentes (da mais recentemente usada para a mais antiga), o botão **+**
para começar uma nova e o botão **−** para apagar a conversa atual. Trocar no seletor
abre aquela conversa; **+** cria e já ativa uma conversa vazia. Cada conversa tem seu
próprio histórico, seus próprios recursos e o seu próprio modo de esforço. **Limpar
conversa** apaga só as mensagens; **−** apaga a conversa inteira — se ela era a última,
o Art cria automaticamente uma **Conversa inicial** vazia.

- `GET /api/state?conversation_id=<id>` — estado da conversa (mensagens, recursos, esforço…).
- `GET|POST /api/conversations` — lista e cria conversas.
- `POST /api/conversations/<id>` — renomeia (`title`) ou muda o esforço (`effort_mode`).
- `DELETE /api/conversations/<id>` — apaga a conversa (o Art mantém sempre uma).
- `DELETE /api/chat?conversation_id=<id>` — limpa as mensagens da conversa.

## Anexar documentos

No compositor, o botão de **clipe** (ou arrastar/soltar, ou colar) anexa arquivos à
próxima mensagem. O backend extrai o texto e o entrega à IA junto com o pedido; o
anexo original fica em `data/anexos/<id>/` com o texto extraído em `texto.txt`.

Formatos com extração automática:

- **texto e código**: `.txt`, `.md`, `.csv`, `.json`, `.xml`, `.html`, `.yaml`, `.py`, `.js`, …
- **Word**: `.docx`/`.docm` (e `.doc` via Microsoft Office instalado);
- **Excel**: `.xlsx`/`.xlsm` (planilhas, células e valores em cache; `.xls` via Office);
- **PowerPoint**: `.pptx`/`.pptm` (e `.ppt` via Office);
- **OpenDocument**: `.odt`, `.ods`, `.odp`;
- **PDF** (via `pypdf`, já incluído em `data/vendor`, com extrator interno de reserva);
- **imagens** (`.png`, `.jpg`, `.webp`, `.bmp`, `.tif`…) por OCR do Tesseract;
- **RTF** e **HTML**.

Limite de 40 MB por arquivo. Se um documento não tiver texto extraível (por exemplo,
PDF digitalizado), o chip avisa e o Art explica. PDFs/planilhas enormes são truncados
no contexto com aviso, para a resposta não estourar.

- `POST /api/anexos` — envia (`{nome, dados_base64}`) e devolve `{ok, anexo, preview}`.
- `GET /api/anexos/<id>/texto` — texto extraído; `GET /api/anexos/<id>/arquivo` — original.
- `DELETE /api/anexos/<id>` — remove o anexo do disco.

## Workspace (espaço de trabalho da conversa)

Cada conversa pode ter **uma pasta de trabalho própria**: clique no botão de **pasta**
no compositor (ou na pílula do Workspace) e escolha a pasta no computador onde o Art
está rodando. A escolha fica **ligada somente àquela conversa** — trocar de conversa
não muda a pasta da outra, e uma conversa nova começa sem Workspace.

Com o Workspace ativo, a IA tem autonomia total **dentro da pasta escolhida**: criar,
ler, editar, mover, copiar e apagar arquivos, pastas e subpastas. Ela faz isso pela API
nativa `workspace` via `call_api` (`listar`, `ler`, `extrair`, `escrever`, `anexar`,
`criar_pasta`, `mover`, `copiar`, `apagar`, `buscar`, `info`), com proteções contra
`..`, caminhos absolutos e links que tentem sair da raiz. A raiz em si nunca pode ser
apagada. O botão "Atualizar" do modal relê a árvore; "Remover Workspace" só desliga a
pasta (nada é apagado).

- `GET /api/workspace?conversation_id=<id>` — workspace + prévia da árvore.
- `POST /api/workspace` — define/limpa (`{conversation_id, caminho}`), só no PC local.
- `POST /api/workspace/selecionar` — abre o seletor de pastas do Windows.

## Barra de esforço (por conversa)

Sob o seletor de conversas, a barra `Automático | 1 | 2 | 3 | 4 | 5` define o esforço
daquela conversa:

- **Automático** — o Art mede o esforço antes de responder e pode se **autoavaliar de
  novo no meio da requisição**: se a pesquisa voltar fraca, ele sobe o nível, pesquisa
  outra vez e revisa a resposta antes de entregar.
- **1 a 5 (fixo)** — o Art obedece o nível escolhido e **não** se autoavalia; o número
  define quantas rodadas de pesquisa, páginas, consultas derivadas e passadas de IA a
  resposta pode gastar.
- **Nível 5 é persistente** — ele não encerra na primeira resposta plausível: verifica se
  o pedido foi realmente solucionado, descobre o que falta, pesquisa de novo e refaz a
  resposta. No modo automático ele para quando o próprio esforço deixa de ser 5; no modo
  fixo ele insiste até resolver (com teto de ciclos/tempo para nunca virar laço infinito).

Orçamento por nível (aplicado à pesquisa autônoma):

| Nível | Rodadas | Fontes | Páginas | Caracteres | Ciclos de autonomia |
|---|---|---|---|---|---|
| 1 | 1 | 3 | 4 | 7.000 | — |
| 2 | 1 | 4 | 6 | 9.000 | — |
| 3 | 2 | 6 | 8 | 12.000 | 1 |
| 4 | 3 | 9 | 12 | 16.000 | 2 |
| 5 | 4 | 12 | 16 | 20.000 | 6 |

## Acessar do celular ou de outro PC

Ao iniciar, o terminal mostra algo como:

```
Art Agent
  neste PC : http://127.0.0.1:8766
  na rede  : http://192.168.1.157:8766
  codigo   : 205044
```

Abra o endereço `na rede` em qualquer aparelho conectado ao mesmo Wi‑Fi. Na primeira vez ele pede o **código de 6 dígitos**; depois disso o aparelho guarda a autorização. O mesmo código aparece e pode ser trocado em **Configurações > Ferramentas > Acesso pela rede**.

A proteção existe porque, sem ela, qualquer um na mesma rede poderia ler sua conversa, usar sua chave de IA e até instalar coisas no seu computador. Com o código:

- a **chave da IA nunca é enviada** para outros aparelhos (o campo aparece vazio e é protegido contra sobrescrita acidental);
- gerar um novo código e desligar a exigência de código só funciona no próprio PC;
- dez códigos errados por minuto bloqueiam temporariamente o aparelho.

Precisa de mais liberdade? `data/config.ini`, seção `[app]`:

| Chave | Padrão | Para que serve |
|---|---|---|
| `host` | `0.0.0.0` | Endereço de escuta. Use `127.0.0.1` para voltar a ser só local. |
| `porta_api` | `8765` | Porta da API. |
| `porta_ui` | `8766` | Porta da interface. |
| `exigir_codigo` | `1` | `0` libera a rede sem código — não recomendado. |
| `acesso_codigo` | gerado | Código de 6 dígitos. |
| `reparos_api` | `3` | Quantas correções automáticas uma API quebrada pode receber. |
| `pesquisa_auto` | `1` | O Art decide sozinho quando pesquisar na internet. |
| `usar_navegador` | `1` | Permite ao Art interagir com o Chromium (mouse/OCR) quando a página exigir. |
| `navegador_visivel` | `0` | `1` abre a janela do Chromium para você assistir (precisa do Chromium completo). |
| `bandeja` | `1` | `1` faz minimizar ir para os ícones ocultos (bandeja do sistema). |
| `voz_idioma` | `pt-BR` | Idioma do ditado por voz. |
| `voz_segundos` | `12` | Quanto tempo o Art ouve o microfone por clique. |

Se o celular não abrir a página, libere as portas `8766` e `8765` no firewall do Windows (ou autorize o Python na primeira execução). Ao trocar `host` ou as portas, reinicie o programa.

## Acionar APIs com "@" na conversa

No campo de mensagem, digite **`@`** e as letras do nome de uma API: aparece uma lista
com as APIs internas (nome, tipo **nativa/local** e descrição). Use **↑/↓** para navegar,
**Enter** ou **Tab** para escolher e **Esc** para fechar; também funciona com o mouse.
Ao escolher, o texto vira `@nome_da_api ` e você continua escrevendo o pedido.

Quando uma API é mencionada com `@nome`, o Art **decide se faz sentido acioná-la** (pela
própria IA) e, se fizer, **executa a API de verdade** — a menção não depende de o modelo
lembrar de emitir `call_api`. O resultado real é injetado no contexto e a resposta é
construída a partir dele; a ação aparece em "Contexto & ações", nos Recursos e nas
Requisições do Pensamento.

- Se a API **não fizer sentido** para o pedido, ela **não é acionada** e o motivo é
  mostrado na resposta (ex.: parâmetro impossível de inferir, API inadequada).
- Se o nome não existir no catálogo, o Art avisa em vez de inventar.
- Mencionar APIs nativas também funciona (ex.: `@web_search`, `@files`).

## Pensar e repensar (raciocínio auditado)

Cada resposta passa por um pipeline decidido por heurística local, sem gastar token:

1. **Esforço** — `esforco_cognitivo.py` mede o pedido (nível 1–5, intenção, profundidade, se precisa de pesquisa) e converte o nível em orçamento de pesquisa e de passadas de IA.
2. **Pensar** — `raciocinio_estruturado.py` monta as fases do plano. Em nível 4–5 o modelo escreve um **rascunho interno real**, salvo no metadado e visível na barra “Pensamento”.
3. **Repensar** — o rascunho é auditado (generalização, certeza sem evidência, hipótese como fato, causalidade fraca, falta de fonte/alternativa/incerteza). As perguntas viram instrução de reescrita e a comparação de rigor fica registrada.
4. **Auditoria final** — o texto entregue também é auditado e o resultado aparece no cartão de cada mensagem. Se o rigor ficar baixo e o esforço estiver em automático, o Art sobe o nível e revisa a resposta antes de entregar.
5. **Autonomia de continuidade** — em nível 3+ ele verifica se o pedido foi *realmente*
   solucionado e, se não foi, continua o próprio trabalho (pesquisa dirigida + resposta
   refeita) sem pedir nova mensagem. Cada ciclo fica registrado no "Pensamento".
6. **Requisições** — dentro de "Pensamento" há uma seção **Requisições** com tudo o que o
   programa pediu (modelo, pesquisa, Chromium/OCR, APIs) e **todas as respostas da IA**,
   com duração e possibilidade de abrir cada pedido/resposta.

Ajuste em **Configurações > Ferramentas**: esforço automático/rápido/padrão/profundo, rascunho ligado/desligado, pesquisa automática e uso do Chromium. `GET /api/pensamento/teste` roda a autoverificação das APIs — de graça.

## Pesquisa na internet (automática, sem botão)

Não existe mais botão de pesquisa: o Art decide sozinho quando precisa consultar a
internet (assuntos atuais, preços, versões, notícias, comparações verificáveis) e faz
isso como uma **API nativa autônoma** (`backend/agente_web.py`):

1. descobrir links em cascata (DuckDuckGo HTML/Lite, Bing, Mojeek, Brave, Searx, Wikipédia);
2. baixar cada página por **HTTP puro** e extrair o artigo principal — sem abrir navegador;
3. avaliar **lacunas** (poucas fontes, termos centrais ausentes, páginas vazias);
4. gerar **novas consultas** (heurística e, em nível 3+, a própria IA) e repetir a busca;
5. converter tudo em Markdown citável, respeitando o orçamento de caracteres do nível;
6. apagar os temporários.

O **Chromium só entra quando é preciso interagir** com a página: telas de login, captcha,
banner de cookies, “ver mais” que depende de clique ou sites que só existem via
JavaScript. Nesse caso o Art abre o Chromium (headless por padrão), tira um screenshot,
usa **OCR (Tesseract)** para encontrar as palavras na imagem, converte a posição para
coordenadas da página e **clica com o mouse**; depois relê o conteúdo. Cada ação aparece
no balão da resposta e as capturas ficam no visualizador.

O OCR usa o `tesseract.exe` instalado no Windows (com o idioma `por`); o executável do
Art não embute o Tesseract. Sem ele, a pesquisa HTTP continua funcionando normalmente —
só o clique por OCR em páginas difíceis fica indisponível. O programa avisa no
diagnóstico quando o Tesseract não é encontrado.

Se você quiser ver o Chromium trabalhando, ligue `navegador_visivel = 1` em
`data/config.ini` (é preciso o Chromium completo, não só o headless shell; o Art avisa
quando só o headless está disponível).

A aba **Ferramentas** mostra motores usados, cache e temporários; `POST /api/search`
devolve `rodadas`, `diagnostico`, `interacoes` e `capturas` da busca autônoma.

## Chromium próprio

O Art pode baixar uma cópia exclusiva do Chromium em `data/navegador` (via Playwright), sempre anônima e sem perfil pessoal. Serve para **interagir** com páginas que dependem de JavaScript, login ou cookies — não para leitura comum, que é HTTP puro. Sem ele, a pesquisa continua no modo leve.

O download é de aproximadamente 120 MB e ocupa cerca de 290 MB em disco (versão *headless*, só o necessário para renderizar), e **só acontece com a sua permissão**, pedida na interface. Para reverter, use **Apagar Chromium** ou remova a pasta.

No `.exe`, o download roda pelo **driver do próprio Playwright** que já vai embutido (`node.exe` + `cli.js`), sem precisar de Python nem de Playwright instalado no `.venv` — foi assim que o erro `No module named playwright.__main__` deixou de existir. Rodando do código, usa o driver do Playwright do Python atual.

## Instalações sob permissão

Nada é instalado em silêncio. **Bibliotecas Python vão para o Python sandbox `data/.venv`** —
o Python do sistema/Windows nunca é tocado. Programas usam winget/choco/scoop quando disponíveis.
Todo pedido vira um aviso com título, motivo e a opção de lembrar a escolha.

O **sandbox `data/.venv`** é criado sozinho na primeira necessidade: rodando do código-fonte
ele usa o Python atual para criar o `.venv`; no `.exe` (sem Python na máquina) o Art baixa
uma cópia **portátil do CPython 3.13** para dentro de `data/.venv/base` e cria o `.venv` a
partir dela. O `.venv` já nasce com **`pip`** funcionando (o backend garante via `ensurepip`
e valida antes de qualquer instalação). Nada precisa ser instalado no Windows e todo esse
processo é **hardcoded no backend** (`backend/sandbox.py`), sem depender de prompts, config
ou decisões da IA. O `site-packages` do sandbox entra no `sys.path`, então as APIs do Art
importam o que foi instalado nele. Em **Configurações > Ferramentas** há o cartão
**Python sandbox (.venv)** para ver o estado, preparar/reparar ou apagar o sandbox.

- **A IA pode pedir instalações sozinha:** quando um pedido exigir um programa do
  computador ou uma biblioteca Python ausente, o Art emite um pedido de instalação
  (`install_program` / `install_python`). Nada é instalado antes da sua resposta.
- **Permissões pendentes (Configurações > Ferramentas):** cada pedido aparece com as
  opções **instalar / não instalar** (um pedido de programa mostra literalmente
  “programa: instalar / não instalar”), além do aviso com a mesma escolha.
- **Notificação do sistema:** quando um pedido de permissão aparece, o Art envia um **toast do Windows** (`backend/notificacao.py`) avisando que ele precisa da sua resposta.
- **Botão no programa:** um botão flutuante **“Permissões · N”** fica pulsando acima do compositor; ele abre o aviso, que lista todos os pedidos pendentes com **Permitir/Recusar** para cada um.
- Interface: **Configurações > Ferramentas**.
- Modelo: ações `install_python`, `install_program` e `install_chromium` em `<art_actions>` apenas *criam o pedido*.
- Se uma API criada importar uma biblioteca ausente, o Art detecta o `ModuleNotFoundError` e já cria o pedido de instalação.

Endpoints: `GET /api/ferramentas`, `POST /api/ferramentas/instalar`, `POST /api/ferramentas/aprovar`, `GET /api/ferramentas/jobs/<id>`, `POST /api/ferramentas/limpar-chromium`, `POST /api/ferramentas/limpar-vendor`, `POST /api/ferramentas/limpar-cache`, `GET /api/notificacao/teste`, `GET /api/sandbox`, `POST /api/sandbox/preparar`, `POST /api/sandbox/limpar`.

## Ditado por voz

O botão de microfone usa o **reconhecimento de fala nativo do Windows**
(`Windows.Media.SpeechRecognition`, via biblioteca `winsdk` instalada em
`data/vendor`) com o microfone padrão do computador. Não depende do navegador —
por isso o antigo erro “not-allowed” do WebView2 não acontece mais.

Requisitos: microfone conectado; microfone permitido para aplicativos da área de
trabalho; e a opção **“Reconhecimento de fala online”** do Windows aceita. Na
primeira vez, o próprio Art explica e oferece **ativar com um clique** (o áudio é
processado pelos serviços de fala da Microsoft, como no ditado do Windows, Win+H).
Ajustes em `data/config.ini`: `voz_idioma` (padrão `pt-BR`) e `voz_segundos`
(padrão `12`).

- `GET /api/voz/status` — motor, idioma e se a fala online está ativa.
- `POST /api/voz/ativar` — aceita a política de fala online (só no próprio PC).
- `POST /api/voz/ouvir` `{"segundos":12}` — ouve e devolve o texto reconhecido.
- Em **Configurações > Ferramentas** há o cartão **Ditado por voz** com o estado e
  um botão **Testar ditado**.

## Janela na bandeja (ícones ocultos)

Ao minimizar, o Art some da barra de tarefas e vai para os **ícones ocultos** do
Windows, com o ícone do programa. No menu da bandeja: **Abrir o Art Agent**,
**Abrir Configurações** e **Sair**. Desligue com `bandeja = 0` em
`data/config.ini`. O ícone usado é `data/icon.ico` (criado a partir da identidade
visual do Art: grafite, dourado e a estrela creme).

## Interface rica nas respostas (botões e modais)

A IA pode desenhar elementos clicáveis dentro da própria resposta com o bloco
`<art_ui>`. O Art valida o JSON (só componentes conhecidos), remove o bloco do texto e a
interface renderiza:

- **buttons** — botões que enviam uma mensagem (“message”), abrem um link (“link”),
  copiam um texto (“copy”) ou abrem um modal (“modal”);
- **card**, **choices**, **progress**, **table**, **divider**;
- **modal** — um diálogo próprio da resposta, com texto, campos (texto, área de texto,
  seleção) e botões; os campos preenchidos são anexados à mensagem enviada.

Exemplo de bloco (emitido pela IA, não pelo usuário):

```json
<art_ui>{"components":[
  {"type":"buttons","title":"Próximos passos","items":[
    {"label":"Ver detalhes","style":"primary","action":{"type":"modal","value":"detalhes"}},
    {"label":"Abrir fonte","action":{"type":"link","value":"https://exemplo.com"}}]},
  {"type":"modal","id":"detalhes","title":"Detalhes","text":"...","buttons":[]}
]}</art_ui>
```

## Painel de recursos (aba Conversar)

Na borda direita da conversa há uma aba vertical **Recursos**. Ao clicar, ela se abre
para a esquerda mostrando, em tempo real:

- **Recursos utilizados**: buscas, páginas, rodadas, passadas de IA, interações, capturas e segundos;
- **Fontes** consultadas (links clicáveis) e **APIs** chamadas (✓/✕);
- **Tarefas criadas**: memórias, skills, APIs, instalações pedidas;
- **Navegador / OCR**: miniaturas das capturas, que abrem o visualizador.

Durante a geração ele acompanha o job ao vivo; depois resume a conversa inteira.

## O navegador dentro do chat

Quando o Chromium é usado para interagir, o que ele vê aparece no próprio balão da resposta — mesmo em headless:

- **só aparece quando ele realmente entra em ação**: uma página que já entrega texto suficiente é lida por HTTP e não mostra tela nenhuma;
- durante a geração, o balão mostra **Pensamentos** (os passos reais, ao vivo) e, logo abaixo, uma **mini tela** com o quadro mais recente, marcada como *ao vivo*;
- ao terminar, a mini tela continua visível no cartão da resposta;
- clicar na mini tela abre o visualizador grande, com a URL, os quadros em sequência e o botão **Abrir a página**.

Cada renderização tira screenshots JPEG (ao abrir e após agir), guardados **apenas em memória** (até 24 quadros) e servidos por `GET /api/navegador/captura/<id>`. Quadros antigos expiram — a mini tela avisa "captura expirada" em vez de quebrar.

## Layout em celular e tablet

A interface se adapta de 320 px a telas largas:

- altura calculada com `100dvh` e variáveis (`--topbar-h`, `--tabbar-h`), então barra do navegador, teclado e *notch* não deformam mais a página;
- até 900 px a navegação vira barra inferior com área segura; a coluna lateral encolhe entre 901 px e 1180 px;
- até 520 px o cabeçalho do chat fica compacto, os botões do compositor diminuem, o texto de ajuda é oculto e o placeholder encurta;
- em telas baixas (celular deitado) o estado de boas-vindas é compactado;
- mini tela, modais, o painel de recursos e os cartões têm altura máxima relativa (`dvh`), sem estourar a largura.

## Onde cada coisa mora

`backend/` é código do programa. `data/` é tudo que o Art cria, edita ou instala — e é gravável mesmo no executável empacotado.

```
backend/          código (servidor, pensador, navegador, agente_web, OCR, voz, bandeja…)
data/             TUDO que é recurso/configuração/conteúdo (nada disso fica no código)
  API/            APIs nativas e as criadas pelo Art
  skills/         skills em Markdown
  anexos/         documentos anexados (original + texto extraído)
  voz/            recursos do ditado por voz + instruções
  prompts.json    prompts editáveis
  data.db         conversas e memórias
  config.ini      configuração
  .venv/          Python sandbox do Art (criado sob demanda; inclui o portátil)
  icon.ico        ícone do programa (bandeja e instalador)
  icone.svg       versão vetorial do ícone
  vendor/         bibliotecas Python instaladas pelo Art (inclui winsdk da voz)
  navegador/      Chromium próprio
  cache/          arquivos temporários de pesquisa
  LEIA-ME-DATA.txt  explica cada arquivo desta pasta
```

As pastas são criadas no primeiro uso. Uma `data/` nova recebe **apenas os recursos que são do programa** (APIs nativas, ícone e textos de referência) — skills, memórias, config, banco e `.venv` começam vazios e são criados pelo próprio Art conforme o uso. O executável empacotado também cria essa pasta sozinho na primeira execução e **não carrega** nada de `data/` de outra instalação.

O **Workspace** não fica dentro de `data/`: é a pasta externa escolhida por conversa, e o caminho fica salvo no banco (`conversations.workspace_path`). Assim o Art trabalha nos arquivos reais do usuário sem copiá-los para dentro do programa.

## Memória, skills e APIs

A memória manual fica na aba Memória; depois de cada resposta, uma chamada curta em segundo plano pode sugerir memórias com base no prompt configurado. Skills ficam em `data/skills/*.md` e APIs em `data/API/*.py`; ambas aparecem na aba Memória com o código completo.

O bloco `<art_actions>` permite criar, atualizar, testar e apagar memórias, skills e APIs. Nas APIs, o campo `test_code` roda um autoteste em subprocesso antes de considerar a criação bem-sucedida. Só as APIs relevantes para o pedido entram no prompt com instruções completas; as demais aparecem em uma linha, para economizar token.

## Rethinking: a API quebrada não encerra a resposta

Quando `create_api` falha no autoteste, o Art não desiste nem entrega uma API quebrada:

1. `data/API/rethinking_api.py` lê o traceback, identifica tipo de erro, linha culpada, se a causa está no código ou no teste, e monta um diagnóstico com correções prováveis.
2. Com esse diagnóstico, a IA reescreve código e autoteste em JSON, o Art grava em `data/API/` e roda o autoteste de novo.
3. Repete até passar, até o limite (`[app] reparos_api`, padrão `3`) ou até não haver progresso — mesmo erro duas vezes ou código idêntico interrompem o laço, para não queimar token à toa.

O resultado aparece no cartão da mensagem: “falhou no primeiro teste, a API de rethinking corrigiu em N tentativa(s) e o autoteste passou”, ou o motivo honesto da parada. O autoteste pode chamar a função pelo nome e importar outras APIs de `data/API`.

Voz usa reconhecimento e síntese disponíveis no navegador.

## Empacotamento: ArtAgent.exe e instalador

O programa fica em um único executável; na primeira execução ele **cria uma pasta
`data/` nova** com as APIs nativas (geradas pelo backend, não copiadas de outra
instalação), o ícone e os textos de referência. O executável **não leva** APIs,
skills ou memórias do seu computador, nem o `.venv`: skills/memórias começam
vazias e o Python sandbox é criado quando necessário.

O ícone oficial é `data/icon.ico` (com `data/icone.svg` e `icon.html`, a página
autocontida que pré-visualiza e reexporta o `.ico` em 16–256 px).

1. **`executar.cmd`** — roda direto do código (não precisa empacotar).
2. **`install.cmd`** — gera `dist\ArtAgent.exe` com o PyInstaller (embute `main.py`,
   `backend/`, `frontend/` e, dentro do backend, apenas os recursos nativos do
   programa). Confere/instala o PyInstaller, usa o ícone `data/icon.ico` e embute a
   biblioteca de voz `winsdk`.
3. **`install.iss`** — script do **Inno Setup 6**: compila `dist\ArtAgent.exe` em um
   instalador (`dist\ArtAgent-Setup.exe`), com atalhos, desinstalador e o mesmo ícone.
   O instalador padrão é **por usuário** (`%LOCALAPPDATA%\Programs\Art Agent`), sem
   precisar de administrador, para a pasta do programa ser gravável.

O executável continua usando `data/` ao lado dele; se essa pasta não puder ser
escrita (por exemplo, instalado em `C:\Program Files`), o Art usa automaticamente
`%LOCALAPPDATA%\ArtAgent\data` e mostra o caminho no terminal e em
**Configurações > Ferramentas > Ambiente**. Para builds one-file, `ART_AGENT_DATA`
continua permitindo escolher a pasta. A instalação de bibliotecas exige um Python
externo com pip — que o próprio Art prepara em `data/.venv`; sem internet na
primeira vez, a aba Ferramentas informa a limitação.

Durante a execução, `data/log.txt` registra erros do backend e da interface. O conteúdo fica acessível pelo botão de sino e o arquivo é removido quando o programa encerra normalmente.

A busca de modelos usa a URL e a chave preenchidas no formulário, mesmo que ainda não tenham sido salvas. URLs terminadas em `/models` ou `/chat/completions` são normalizadas antes de montar a chamada. Sem chave, o app pede a chave e não chama o provedor.
