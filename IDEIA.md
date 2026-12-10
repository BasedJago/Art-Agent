Crie o seguinte programa:

# APARENCIA
- Abas lateralizadas com as abas cor ovo claro que ao passar o mouse por cima escurece a aba e a letra dela
- Páginas em um branco acizentado extremamente claro que onde o mouse estiver em cima ou passando ele cria um rastro muito curo meio amarelado muito claro.

# IDEIA
- Quero um programa Agente de IA extremamente básico, onde consiga conversar, tanto por texto quanto por voz, com uma IA com dados internos. 
- A IA deve ter um perfilzinho próprio no canto superior direito que ao clicar mostra as falas, as memórias etc.
- As memórias não são permanentes, tento uma API própria interna para ir mandando para a IA para se vai criar a memória, se vai manter as que existem ou se vai deletar as que existem ou se vai criar memórias derivadas das que já existem (geralmente a resposta para essa API própria deve ser curta)
- Nas respostas do chat deve ter um contexto inteligente, visto que não quero gastar tanto token, portanto, uma boa parte dos pedidos devem ser lidados internamente com APIs próprias.
- Deve ter, na resposta da IA, a barrinha '>' oculta de pensamento (deve ser o pensamento real). O programa deve ser capaz de pensar e repensar através do nível de esforço autoinduzido que ele pode ter, podendo ele mesmo se auto diagnosticar no esforço necessário. Deve ter APIs para tal.
- Crie uma API de pesquisa na internet em que ele pesquisa links e depois entra em cada página e baixa a página toda, transforma em arquivos '.md' para mandar para a IA e depois deleta o baixado, transformando ou não em memória.
- Otimize o programa para a IA sempre responder rapidamente.
- O programa deve ser otimizado para mobile e computador.

## ABAS
- Conversar: aba com a conversa da IA.
- Memória: aqui mostra a memória completa consolidada, com as skills, com as APIs próprias criadas etc.
- Configurações: aqui terão subabas próprias, inclusive personalizaçaõ básica.
-- Tem uma subaba chamada "IA" onde eu cadastro a IA. Ele deve ter nela uma caixa de seleção de IAs mais famosas do mercado (se eu selecionar ele preencher o URL automaticamente). Abaixo deve ter uma caixa de escrita com o URL e outro com a KEY. Abaixo disso deve ter uma caixa de seleção de modelos com um botão refresh ao lado que, se tiver uma key já cadastrada, ele deve buscar os modelos disponíveis. 

# ARQUIVOS
- Uma pasta de backend com os arquivos backend dentro dela
- Uma pasta de frontend com os arquivos frontend nela
- Ele deve criar uma pasta "data" com um 'data.db' e um 'config.ini' dentro dela onde o programa estiver, mesmo quando transformado em um arquivo puro de '.exe'.
- Um arquivo de inicialização para todo o porgrama em 'main.py' com webview bem otimizado.
- Dentro da pasta 'data' deve ter um 'prompts.json' onde aqui mostra todos os prompts que a IA irá usar. Se ele não existir, deve ter um 'prompt.py' que crie essa json automaticamente com os prompts, mas ele deve criar apenas se não existir e não deve modificar ou recriar quando existir, pois posso acabar personalizando ele. Deve ter uma subaba 'prompts' em configurações para eu conseguir criar, deletar ou modificar os prompts já existentes. 

## SUBOTIMIZAÇÕES DOS ARQUIVOS
- Dentro de backend devem ter os backend completo em python
- Deve ter alguns APIs internos (salvos na pasta 'API') como acessar site ou criar '.txt/.py/etc.'. Coisas básicas. O próprio programa pode criar uma API própria quando ele achar necessário, sempre testando a si mesmo.

# OBSERVACOES
