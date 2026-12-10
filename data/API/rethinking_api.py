# -*- coding: utf-8 -*-
"""Rethinking de APIs: não deixa a resposta terminar com uma API quebrada.

Quando o Art cria uma API e o autoteste falha, esta API entra em ação. Ela faz
duas coisas:

1. **Diagnóstico puro (custo zero)** — lê o traceback, identifica o tipo de erro,
   a linha culpada, se o problema parece estar no código da API ou no teste, e
   produz uma lista de correções prováveis.
2. **Briefing de reparo** — monta o pedido que volta para a IA com o código, o
   teste, o erro e o diagnóstico, exigindo uma correção completa em JSON.

O laço de tentativas fica no `backend/server.py`; aqui ficam apenas as regras,
para poderem ser testadas sem gastar token nenhum.
"""

from __future__ import annotations

import json
import re

API_PROMPT = {
    'rascunho': 'Diagnostica e orienta o conserto de uma API que falhou no autoteste: identifica o tipo de erro no traceback, a linha culpada, se a causa está no código da API ou no teste, e devolve correções prováveis mais um briefing pronto para a IA reescrever o código até passar.',
    'como_ativar': 'Acionada automaticamente quando create_api falha no autoteste. Também pode ser chamada à mão: analisar_erro(erro, codigo, test_code) para o diagnóstico e montar_prompt_correcao(...) para o briefing.',
    'formato_resposta': 'analisar_erro -> dict(tipo, mensagem, linha, trecho_linha, onde, causa_provavel, correcoes[], perguntas[], resumo). montar_prompt_correcao -> str. validar_correcao -> dict(ok, code, test_code, explicacao, motivo). decidir_continuar -> dict(continuar, motivo).',
    'como_interpretar': 'Use causa_provavel e correcoes como hipóteses, não como verdade: confirme no trecho apontado. onde=codigo significa que a API está errada; onde=teste significa que o autoteste está errado; onde=ambiente significa dependência ou rede. Nunca declare sucesso sem rodar o autoteste de novo.',
}

# Cada tipo de erro mapeia para causa provável + correções concretas.
_CATALOGO = {
    'SyntaxError': {
        'causa': 'O arquivo nem chega a rodar: falta parêntese, dois-pontos, vírgula ou há indentação inconsistente.',
        'correcoes': [
            'Revise a linha apontada e as duas anteriores (erros de sintaxe costumam aparecer depois da causa).',
            'Confira se todo bloco abriu com ":" e se a indentação usa 4 espaços de forma consistente.',
            'Garanta que strings longas não ficaram sem fechar.',
        ],
        'onde': 'codigo',
    },
    'IndentationError': {
        'causa': 'Indentação inconsistente entre linhas do mesmo bloco.',
        'correcoes': ['Use 4 espaços por nível, sem misturar tab e espaço.', 'Alinhe o corpo da função após o ":"'],
        'onde': 'codigo',
    },
    'NameError': {
        'causa': 'Um nome usado não existe no escopo: variável com erro de digitação, função não definida ou import faltando.',
        'correcoes': [
            'Confira se a função existe com exatamente esse nome (maiúsculas contam).',
            'Se for biblioteca, adicione o import no topo.',
            'Se for variável, verifique se ela foi inicializada antes do uso.',
        ],
        'onde': 'codigo',
    },
    'UnboundLocalError': {
        'causa': 'A variável é usada antes de receber valor dentro da função.',
        'correcoes': ['Inicialize com um valor padrão antes do primeiro uso.'],
        'onde': 'codigo',
    },
    'ModuleNotFoundError': {
        'causa': 'A biblioteca importada não está instalada no ambiente do Art.',
        'correcoes': [
            'Se a biblioteca for opcional, trate o ImportError e ofereça um caminho alternativo.',
            'Se for essencial, o Art precisa pedir permissão para instalar o pacote (install_python).',
        ],
        'onde': 'ambiente',
    },
    'ImportError': {
        'causa': 'O módulo existe mas o nome importado não, ou há import circular.',
        'correcoes': ['Confira o nome do símbolo importado.', 'Mova imports locais para dentro da função se houver ciclo.'],
        'onde': 'codigo',
    },
    'TypeError': {
        'causa': 'Chamada com quantidade ou tipo de argumento incompatível.',
        'correcoes': [
            'Compare a assinatura da função com a chamada usada no teste.',
            'Se um argumento pode faltar, dê valor padrão.',
            'Garanta que o valor devolvido não seja None quando o teste espera algo.',
        ],
        'onde': 'codigo',
    },
    'AttributeError': {
        'causa': 'O objeto não tem o atributo chamado — frequentemente porque é None ou é outro tipo.',
        'correcoes': ['Imprima/valide o tipo do objeto antes de acessar o atributo.', 'Trate o caso None explicitamente.'],
        'onde': 'codigo',
    },
    'KeyError': {
        'causa': 'A chave acessada não existe no dicionário.',
        'correcoes': ['Use .get() com valor padrão.', 'Valide a chave antes do acesso.'],
        'onde': 'codigo',
    },
    'IndexError': {
        'causa': 'Índice fora do tamanho da lista.',
        'correcoes': ['Verifique se a lista não está vazia antes de acessar o índice.'],
        'onde': 'codigo',
    },
    'ZeroDivisionError': {
        'causa': 'Divisão por zero.',
        'correcoes': ['Proteja o divisor com uma verificação e devolva um valor coerente.'],
        'onde': 'codigo',
    },
    'ValueError': {
        'causa': 'O valor recebido não serve para a operação (conversão, desempacotamento).',
        'correcoes': ['Valide a entrada antes de converter.', 'Trate o caso inválido com retorno claro.'],
        'onde': 'codigo',
    },
    'AssertionError': {
        'causa': 'A função rodou, mas devolveu algo diferente do que o teste espera.',
        'correcoes': [
            'Descubra quem está errado: leia a asserção e o retorno real.',
            'Se o retorno está certo, corrija o teste; se não, corrija a função.',
            'Evite enfraquecer o teste só para ele passar.',
        ],
        'onde': 'teste',
    },
    'URLError': {
        'causa': 'Chamada de rede falhou (sem internet, URL inválida ou bloqueio).',
        'correcoes': [
            'O autoteste não deve depender de rede: use dados de exemplo ou simule a resposta.',
            'Trate exceções de rede dentro da função.',
        ],
        'onde': 'teste',
    },
    'HTTPError': {
        'causa': 'O servidor respondeu com erro HTTP.',
        'correcoes': ['Trate o código HTTP e não presuma sucesso.', 'No teste, use dados locais em vez de rede.'],
        'onde': 'teste',
    },
    'TimeoutError': {
        'causa': 'A operação excedeu o tempo.',
        'correcoes': ['Reduza o trabalho do teste ou simule a chamada lenta.', 'Defina timeout explícito e trate o erro.'],
        'onde': 'ambiente',
    },
}

_ORDEM = list(_CATALOGO.keys())


def _tipo_erro(texto: str) -> str:
    """Último tipo de exceção citado no traceback."""
    achados = re.findall(r'\b([A-Z][A-Za-z]*(?:Error|Exception))\b', texto or '')
    if not achados:
        if 'assert' in (texto or '').lower():
            return 'AssertionError'
        return ''
    return achados[-1]


def _linha_do_erro(texto: str):
    """Número de linha do último frame do traceback."""
    achados = re.findall(r'line (\d+)', texto or '')
    return int(achados[-1]) if achados else None


def _mensagem_curta(texto: str) -> str:
    linhas = [l.strip() for l in str(texto or '').strip().splitlines() if l.strip()]
    if not linhas:
        return ''
    return linhas[-1][:400]


def _onde_esta(erro: str, codigo: str, test_code: str, tipo: str) -> str:
    """Tenta decidir se a falha nasceu no código da API, no teste ou no ambiente."""
    if tipo in ('ModuleNotFoundError', 'ImportError', 'TimeoutError', 'URLError', 'HTTPError'):
        return 'ambiente'
    if tipo in ('AssertionError',):
        return 'teste'
    linha = _linha_do_erro(erro)
    linhas_codigo = len((codigo or '').splitlines())
    if linha and test_code:
        # A execução do teste começa depois do módulo: linha grande pende para o teste.
        if linha > linhas_codigo + 1:
            return 'teste'
    # Nome citado no erro existe só no teste?
    nomes = re.findall(r"name '([A-Za-z_][A-Za-z0-9_]*)'", erro or '')
    for nome in nomes:
        if re.search(r'\b' + re.escape(nome) + r'\b', test_code or '') and not re.search(
                r'\bdef\s+' + re.escape(nome) + r'\b|\b' + re.escape(nome) + r'\s*=', codigo or ''):
            return 'teste'
    return _CATALOGO.get(tipo, {}).get('onde', 'codigo')


def _trecho(codigo: str, linha):
    linhas = (codigo or '').splitlines()
    if not linha or linha < 1 or linha > len(linhas):
        return ''
    return linhas[linha - 1].strip()[:240]


def analisar_erro(erro, codigo='', test_code='') -> dict:
    """Diagnóstico determinístico de um autoteste que falhou."""
    erro = str(erro or '')
    tipo = _tipo_erro(erro)
    info = _CATALOGO.get(tipo, {
        'causa': 'O traceback não corresponde a um padrão conhecido; leia o texto completo.',
        'correcoes': [
            'Leia a mensagem final do erro e a primeira linha do seu código citada nela.',
            'Reduza o teste ao caso mínimo que falha.',
            'Se depender de rede ou de arquivo externo, simule a entrada.',
        ],
        'onde': 'desconhecido',
    })
    linha = _linha_do_erro(erro)
    onde = _onde_esta(erro, codigo, test_code, tipo)
    mensagem = _mensagem_curta(erro)

    correcoes = list(info['correcoes'])
    if onde == 'teste':
        correcoes.insert(0, 'O indício aponta para o TESTE: confira se ele usa a função como ela foi definida.')
    elif onde == 'ambiente':
        correcoes.insert(0, 'O indício aponta para o AMBIENTE: evite rede/arquivos no autoteste ou trate a falha.')

    perguntas = [
        'Qual linha exata levantou o erro e o que ela assume que é verdade?',
        'O teste chama a função como ela foi definida (nome e argumentos)?',
        'A função precisa de rede, arquivo ou biblioteca externa? Deveria?',
    ]
    if tipo == 'AssertionError':
        perguntas.insert(0, 'Qual valor real a função devolveu e qual o teste esperava?')

    return {
        'tipo': tipo or 'desconhecido',
        'mensagem': mensagem,
        'linha': linha,
        'trecho_linha': _trecho(codigo, linha),
        'onde': onde,
        'causa_provavel': info['causa'],
        'correcoes': correcoes,
        'perguntas': perguntas,
        'resumo': '{tipo} na linha {linha} ({onde}): {causa}'.format(
            tipo=tipo or 'erro', linha=linha or '?', onde=onde, causa=info['causa']),
    }


def _normalizar_erro(erro: str) -> str:
    """Chave para detectar repetição (mesmo erro duas vezes = sem progresso)."""
    texto = str(erro or '')
    tipo = _tipo_erro(texto)
    if not tipo:
        # Sem tipo reconhecível (ex.: correção inutilizável) não dá para afirmar
        # que é o mesmo erro: continua valendo tentar de novo.
        return ''
    linha = _linha_do_erro(texto)
    return '{}:{}'.format(tipo, linha)


def decidir_continuar(tentativas, limite=3, erro_atual='', codigo_igual=False) -> dict:
    """Evita laço infinito: para quando não há progresso ou o limite chegou."""
    tentativas = list(tentativas or [])
    try:
        limite = max(1, int(limite))
    except (TypeError, ValueError):
        limite = 3
    if codigo_igual:
        return {'continuar': False, 'motivo': 'a correção devolveu o mesmo código de antes'}
    if len(tentativas) >= limite:
        return {'continuar': False, 'motivo': 'limite de {} tentativa(s) atingido'.format(limite)}
    if len(tentativas) >= 2:
        ultimos = [_normalizar_erro(t.get('erro')) for t in tentativas[-2:]]
        if ultimos[0] and ultimos[0] == ultimos[1]:
            return {'continuar': False,
                    'motivo': 'o mesmo erro ({}) se repetiu; vou parar de insistir no mesmo caminho'.format(ultimos[-1])}
    return {'continuar': True, 'motivo': 'ainda vale mais uma correção'}


def montar_prompt_correcao(nome, codigo, test_code, erro, diagnostico=None,
                           tentativas=None) -> str:
    """Briefing para a IA devolver o código corrigido (JSON puro)."""
    diagnostico = diagnostico or analisar_erro(erro, codigo, test_code)
    historico = ''
    if tentativas:
        linhas = []
        for item in tentativas[-3:]:
            linhas.append('- tentativa {n}: {e}'.format(
                n=item.get('tentativa', '?'), e=str(item.get('erro') or '')[:220]))
        historico = '\nTentativas anteriores que também falharam (não repita a mesma abordagem):\n' + '\n'.join(linhas)

    return """Você está consertando uma API Python interna do Art que NÃO passou no autoteste.

API: {nome}

DIAGNÓSTICO DO ERRO
- Tipo: {tipo}
- Linha: {linha}
- Onde: {onde}
- Causa provável: {causa}
- Resumo: {resumo}

CORREÇÕES PROVÁVEIS
{correcoes}

PERGUNTAS QUE VOCÊ DEVE RESPONDER ANTES DE REESCREVER
{perguntas}
{historico}

CÓDIGO ATUAL
```python
{codigo}
```

AUTOTESTE ATUAL
```python
{teste}
```

ERRO COMPLETO
{erro}

REGRAS DA CORREÇÃO
- Resolva a causa, não esconda o erro com try/except genérico.
- O autoteste precisa continuar verificando algo real; não enfraqueça a asserção só para passar.
- O autoteste não pode depender de internet, de dados que mudam nem de arquivos externos: use exemplos fixos.
- Mantenha `API_PROMPT` com os quatro campos (rascunho, como_ativar, formato_resposta, como_interpretar).
- Se uma biblioteca externa for indispensável, importe dentro de try e devolva uma mensagem clara.
- Responda SOMENTE com JSON válido, sem texto antes ou depois:
{{"code": "código python completo", "test_code": "autoteste completo", "explicacao": "o que estava errado e o que mudou"}}
""".format(
        nome=nome,
        tipo=diagnostico['tipo'],
        linha=diagnostico.get('linha') or '?',
        onde=diagnostico['onde'],
        causa=diagnostico['causa_provavel'],
        resumo=diagnostico['resumo'],
        correcoes='\n'.join('- ' + c for c in diagnostico['correcoes']),
        perguntas='\n'.join('- ' + p for p in diagnostico['perguntas']),
        historico=historico,
        codigo=(codigo or '').strip()[:12000],
        teste=(test_code or '(sem autoteste)').strip()[:6000],
    erro=(erro or '').strip()[:4000],
    )


def validar_correcao(resposta: str) -> dict:
    """Extrai e valida o JSON devolvido pela IA."""
    texto = str(resposta or '')
    if not texto.strip():
        return {'ok': False, 'motivo': 'resposta vazia da IA'}

    candidatos = []
    cerca = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', texto)
    if cerca:
        candidatos.append(cerca.group(1))
    inicio = texto.find('{')
    fim = texto.rfind('}')
    if inicio != -1 and fim > inicio:
        candidatos.append(texto[inicio:fim + 1])

    dados = None
    for candidato in candidatos:
        try:
            dados = json.loads(candidato)
            break
        except ValueError:
            continue
    if not isinstance(dados, dict):
        return {'ok': False, 'motivo': 'não encontrei JSON válido na resposta'}

    codigo = dados.get('code')
    if not isinstance(codigo, str) or 'def ' not in codigo:
        return {'ok': False, 'motivo': 'o campo "code" não contém uma função Python'}
    try:
        compile(codigo, '<correcao>', 'exec')
    except SyntaxError as exc:
        return {'ok': False, 'motivo': 'o código devolvido nem compila (linha {}: {})'.format(
            exc.lineno, exc.msg)}

    test_code = dados.get('test_code')
    if test_code is not None and not isinstance(test_code, str):
        test_code = ''
    if test_code and 'assert' not in test_code:
        test_code = ''  # sem asserção não é teste de verdade

    return {
        'ok': True,
        'code': codigo.strip(),
        'test_code': (test_code or '').strip(),
        'explicacao': str(dados.get('explicacao') or '')[:600],
        'motivo': '',
    }


def resumo_reparo(historico) -> str:
    """Frase curta para o usuário sobre o laço de reparo."""
    historico = list(historico or [])
    if not historico:
        return ''
    falhas = [h for h in historico if h.get('erro')]
    if not falhas:
        return '{} tentativa(s) de reparo, sem erro registrado.'.format(len(historico))
    ultimo = falhas[-1]
    return '{} tentativa(s); último erro: {}'.format(len(historico), str(ultimo.get('erro'))[:160])


def testar() -> dict:
    """Autoteste determinístico (não chama IA, não toca em arquivos)."""
    casos = {}

    d1 = analisar_erro("NameError: name 'calcular_total' is not defined", 'def total(): pass', 'assert calcular_total()')
    casos['NameError'] = d1['tipo'] == 'NameError'

    d2 = analisar_erro("AssertionError: assert 3 == 4", 'def dobro(x): return x * 2', 'assert dobro(2) == 4')
    casos['AssertionError'] = d2['tipo'] == 'AssertionError'

    d3 = analisar_erro("ModuleNotFoundError: No module named 'trafilatura'", 'import trafilatura', 'assert trafilatura')
    casos['Ambiente'] = d3['onde'] == 'ambiente'

    r1 = validar_correcao('```json\n{"code": "def soma(a, b):\\n    return a + b\\n", "test_code": "assert soma(1,2)==3", "explicacao": "ok"}\n```')
    casos['JSON com cerca'] = r1['ok'] is True

    r2 = validar_correcao('desculpe, não consegui')
    casos['JSON inválido'] = r2['ok'] is False

    r3 = validar_correcao('{"code": "def x(:", "test_code": ""}')
    casos['Código inválido'] = r3['ok'] is False

    dec = decidir_continuar([{'erro': 'NameError: line 1'}, {'erro': 'NameError: line 1'}], limite=3)
    casos['Para quando repete'] = dec['continuar'] is False

    prompt = montar_prompt_correcao('minha_api', 'def x(): pass', 'assert x()', 'TypeError: ...', d1, [])
    casos['Prompt tem JSON'] = '"code"' in prompt

    return {'ok': all(casos.values()), 'casos': casos}


if __name__ == '__main__':
    import json as _json
    print(_json.dumps(testar(), ensure_ascii=False, indent=2))
