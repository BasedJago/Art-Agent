# -*- coding: utf-8 -*-
"""Esforço cognitivo: decide QUANTO pensar antes de gastar qualquer token.

Esta é a "API pura" do raciocínio: nenhuma chamada de modelo, nenhum custo,
nenhuma espera de rede. Só regras explícitas sobre o texto do pedido. O
objetivo é responder rápido o que é simples e reservar o esforço caro
(rascunho + auditoria + repensamento) para o que realmente exige.

Uso típico:
    plano = diagnosticar('Compare PostgreSQL e MySQL para um app de 50 mil usuários')
    plano['nivel']            # -> 4
    plano['usar_rascunho']    # -> True  (vale uma segunda passada)
    plano['profundidade']     # -> 'profunda'
"""

from __future__ import annotations

import re
import unicodedata

API_PROMPT = {
    'rascunho': 'Diagnostica o esforço cognitivo necessário (nível 1-5) para um pedido, sem chamar nenhum modelo: classifica intenção, detecta se precisa de pesquisa na web, se vale rascunho interno, se vale repensamento, escolhe a profundidade e converte o nível em orçamento concreto (rodadas de pesquisa, páginas, fontes, consultas derivadas e passadas de IA).',
    'como_ativar': 'Ação automática do Art antes de responder: use diagnosticar(mensagem, historico, modo, nivel_forcado) para decidir o custo do raciocínio, orcamento_por_nivel(nivel) para os limites e reavaliar(plano, achados) no meio da requisição para subir ou parar o esforço. Pode ser chamada via call_api quando quiser justificar o esforço.',
    'formato_resposta': 'diagnosticar -> dict(nivel, profundidade, intencao, usar_pesquisa, usar_rascunho, usar_rethinking, manual, nivel_forcado, orcamento{rodadas_pesquisa,max_fontes,max_paginas,chars,consultas_extra,passadas_ia,ciclos_autonomia,segundos_autonomia,passadas_autonomia}, motivos[], sinais{}, explicacao, custo). reavaliar -> dict(nivel, mudou, continuar_pesquisa, motivos[], motivo). orcamento_por_nivel -> dict. nivel_manual(modo) -> int|None.',
    'como_interpretar': 'nivel 1-2 significa responder direto sem passadas extras. nivel 3 pede plano, auditoria e pesquisa moderada. nivel 4-5 pede rascunho interno real, repensamento e pesquisa multi-rodada. Em nivel 5 o Art é PERSISTENTE: ele se autoavalia em ciclos (ciclos_autonomia), pesquisa o que falta e refaz a resposta até o pedido estar solucionado; no modo automático ele encerra quando o esforço deixa de ser 5 (esforco_sugerido menor ou já resolvido). manual=True significa que o usuário fixou o nível na conversa: a persistência do nível 5 continua, mas o nível não muda sozinho. reavaliar.continuar_pesquisa=True indica que ainda faltam fontes e vale outra rodada.',
}

# ---------------------------------------------------------------------------
# Normalização
# ---------------------------------------------------------------------------

_ACENTOS = {
    'á': 'a', 'à': 'a', 'â': 'a', 'ã': 'a', 'ä': 'a',
    'é': 'e', 'è': 'e', 'ê': 'e', 'ë': 'e',
    'í': 'i', 'ì': 'i', 'î': 'i', 'ï': 'i',
    'ó': 'o', 'ò': 'o', 'ô': 'o', 'õ': 'o', 'ö': 'o',
    'ú': 'u', 'ù': 'u', 'û': 'u', 'ü': 'u',
    'ç': 'c', 'ñ': 'n',
}
_RE_URL = re.compile(r'https?://\S+')
_RE_CODE = re.compile(r'```[\s\S]*?```')
_RE_PALAVRA = re.compile(r'[a-z0-9_]{2,}')


def normalizar(texto) -> str:
    """Minúsculas, sem acento e sem URLs — base de comparação dos gatilhos."""
    bruto = unicodedata.normalize('NFKD', str(texto or '')).lower()
    sem_acento = ''.join(_ACENTOS.get(c, c) for c in bruto)
    sem_acento = re.sub(r'[\u0300-\u036f]', '', sem_acento)
    return _RE_URL.sub(' ', sem_acento)


# ---------------------------------------------------------------------------
# Léxicos (todos em texto normalizado, sem acento)
# ---------------------------------------------------------------------------

_GATILHOS_RIGOR = (
    'pense bem', 'pense de novo', 'repense', 'reflita', 'revis', 'revise',
    'analise a fundo', 'analise profundamente', 'quero rigor', 'com rigor',
    'tem certeza', 'confere isso', 'checa', 'nao quero achismo', 'cuidado',
    'seja rigoroso', 'mostre o raciocinio', 'explique seu raciocinio',
    'quais os riscos', 'o que pode dar errado', 'premortem', 'advogado do diabo',
)

_GATILHOS_PESQUISA = (
    'hoje', 'agora', 'atualmente', 'noticia', 'noticias', 'cotacao', 'preco',
    'quanto custa', 'lancamento', 'versao mais recente', 'ultima versao',
    'novo', 'recente', 'em 2024', 'em 2025', 'em 2026', 'this year',
    'quem e o atual', 'qual o melhor de', 'ultimas', 'tendencia', 'mercado hoje',
)

_GATILHOS_DECISAO = (
    'devo', 'vale a pena', 'melhor opcao', 'comparar', 'compare', 'versus', ' vs ',
    'qual escolher', 'escolher entre', 'recomenda', 'recomendaria', 'decidir',
    'migrar', 'trocar', 'investir', 'contratar', 'demitir', 'publicar',
    'arquitetura', 'estrutura do projeto', 'roadmap', 'plano de', 'planeje',
    'estrategia', 'prioridade', 'trade-off', 'tradeoff',
)

_GATILHOS_RISCO = (
    'risco', 'seguranca', 'lgpd', 'privacidade', 'perder', 'falhar', 'falha',
    'problema', 'bug', 'erro', 'nao funciona', 'quebrou', 'vazamento',
    'benchmark', 'desempenho', 'performance', 'escala', 'produção', 'producao',
)

_GATILHOS_TECNICO = (
    'codigo', 'função', 'funcao', 'classe', 'python', 'javascript', 'typescript',
    'sql', 'api', 'servidor', 'banco de dados', 'algoritmo', 'regex', 'docker',
    'kubernetes', 'deploy', 'refator', 'teste', 'testes', 'unit', 'debug',
)

_GATILHOS_ANALITICO = (
    'por que', 'porque', 'como funciona', 'explique', 'explica', 'analise',
    'analise critica', 'vantagens', 'desvantagens', 'diferenca', 'diferencas',
    'prós', 'pros', 'contras', 'implicac', 'consequencia', 'causa', 'efeito',
)

_GATILHOS_CRIATIVO = (
    'escreva', 'crie', 'criar', 'invente', 'roteiro', 'poema', 'historia',
    'slogan', 'nome para', 'ideias', 'brainstorm', 'sugira',
)

_GATILHOS_ACAO = (
    'instale', 'instalar', 'baixe', 'baixar', 'execute', 'executar', 'rode',
    'gere um arquivo', 'salve', 'crie uma api', 'crie uma skill', 'busque',
    'pesquise', 'abra', 'abrir',
)

_SAUDACOES = (
    'oi', 'ola', 'bom dia', 'boa tarde', 'boa noite', 'e ai', 'opa',
    'tudo bem', 'obrigado', 'obrigada', 'valeu', 'ok', 'certo', 'entendi',
    'sim', 'nao', 'talvez', 'legal', 'perfeito',
)

_RE_ORCAMENTO = re.compile(r'\b(em \d+ (?:minutos?|horas?|dias?)|ate (?:sexta|amanha|segunda)|prazo)\b')


# ---------------------------------------------------------------------------
# Classificação
# ---------------------------------------------------------------------------

def _contar(termos, texto: str) -> int:
    return sum(1 for termo in termos if termo in texto)


def classificar_intencao(mensagem: str) -> str:
    """Rótulo grosseiro e explicável da intenção principal do pedido."""
    texto = normalizar(mensagem)
    if not texto.strip():
        return 'vazio'
    palavras = _RE_PALAVRA.findall(texto)
    if len(palavras) <= 4 and any(texto.strip().startswith(s) for s in _SAUDACOES):
        return 'conversa'
    pontos = {
        'acao': _contar(_GATILHOS_ACAO, texto) * 2,
        'decisao': _contar(_GATILHOS_DECISAO, texto) * 2,
        'tecnico': _contar(_GATILHOS_TECNICO, texto) * 2,
        'analitico': _contar(_GATILHOS_ANALITICO, texto) * 2,
        'criativo': _contar(_GATILHOS_CRIATIVO, texto) * 2,
        'risco': _contar(_GATILHOS_RISCO, texto),
    }
    melhor = max(pontos.items(), key=lambda par: par[1])
    if melhor[1] == 0:
        return 'factual' if '?' in texto else 'conversa'
    return melhor[0]


def palavras_chave(mensagem: str, limite: int = 12) -> list:
    """Palavras de conteúdo do pedido, sem stopwords, para orientar a busca."""
    texto = normalizar(_RE_CODE.sub(' ', str(mensagem or '')))
    paradas = {
        'que', 'qual', 'quais', 'como', 'para', 'com', 'sem', 'por', 'dos',
        'das', 'uma', 'uns', 'umas', 'mais', 'menos', 'muito', 'pouco',
        'voce', 'pode', 'poderia', 'quero', 'gostaria', 'preciso', 'favor',
        'faz', 'fazer', 'meu', 'minha', 'seu', 'sua', 'isso', 'esse', 'essa',
        'este', 'esta', 'aqui', 'ali', 'entao', 'porque', 'quando', 'onde',
        'sobre', 'entre', 'tambem', 'ainda', 'depois', 'antes', 'agora',
        'the', 'and', 'for', 'with', 'that', 'this',
    }
    vistos, saida = set(), []
    for palavra in _RE_PALAVRA.findall(texto):
        if palavra in paradas or palavra in vistos or len(palavra) < 3:
            continue
        vistos.add(palavra)
        saida.append(palavra)
        if len(saida) >= limite:
            break
    return saida


def _sinais(mensagem: str, historico: list | None) -> dict:
    texto = normalizar(mensagem)
    cru = str(mensagem or '')
    palavras = _RE_PALAVRA.findall(texto)
    sinais = {
        'caracteres': len(cru),
        'palavras': len(palavras),
        'perguntas': cru.count('?'),
        'tem_codigo': bool(_RE_CODE.search(cru)) or _contar(_GATILHOS_TECNICO, texto) > 1,
        'listas': len(re.findall(r'(?m)^\s*(?:[-*]|\d+[.)])\s+', cru)),
        'rigor_pedido': _contar(_GATILHOS_RIGOR, texto),
        'pesquisa_sugerida': _contar(_GATILHOS_PESQUISA, texto),
        'decisao': _contar(_GATILHOS_DECISAO, texto),
        'risco': _contar(_GATILHOS_RISCO, texto),
        'prazo': bool(_RE_ORCAMENTO.search(texto)),
        'historico': len(historico or []),
    }
    sinais['multiplas_perguntas'] = sinais['perguntas'] >= 2
    return sinais


def _nivel_por_sinais(sinais: dict) -> tuple:
    nivel = 1
    motivos = []

    if sinais['caracteres'] > 1400 or sinais['palavras'] > 220:
        nivel += 2
        motivos.append('pedido longo com muitos detalhes')
    elif sinais['caracteres'] > 550 or sinais['palavras'] > 90:
        nivel += 1
        motivos.append('pedido com contexto acima do trivial')

    if sinais['perguntas'] >= 4:
        nivel += 2
        motivos.append('quatro ou mais perguntas no mesmo pedido')
    elif sinais['multiplas_perguntas']:
        nivel += 1
        motivos.append('perguntas encadeadas')

    if sinais['tem_codigo']:
        nivel += 1
        motivos.append('envolve código ou decisão técnica')

    if sinais['listas'] >= 3:
        nivel += 1
        motivos.append('pedido estruturado em vários itens')

    if sinais['decisao']:
        nivel += 1
        motivos.append('pede escolha entre opções')

    if sinais['risco']:
        nivel += 1
        motivos.append('toca em risco, falha ou segurança')

    if sinais['decisao'] and sinais['risco']:
        nivel += 1
        motivos.append('a escolha vem acompanhada de risco explícito')

    if sinais['prazo']:
        motivos.append('tem prazo ou consequência de tempo')

    if sinais['rigor_pedido']:
        nivel = max(nivel, 4)
        motivos.append('você pediu rigor explicitamente')
        if sinais['decisao'] and sinais['risco']:
            nivel = max(nivel, 5)
            motivos.append('rigor pedido sobre uma decisão com risco')

    return nivel, motivos


_MODO_FORCADO = {
    'rapida': ('rapida', 2),
    'rapido': ('rapida', 2),
    'padrao': ('padrao', 3),
    'normal': ('padrao', 3),
    'profunda': ('profunda', 5),
    'profundo': ('profunda', 5),
}


# ---------------------------------------------------------------------------
# Orçamento: o esforço vira números concretos de pesquisa e de passadas de IA
# ---------------------------------------------------------------------------

# O esforço não é só "pensar mais": ele compra mais rodadas de pesquisa, mais
# páginas lidas, mais consultas derivadas e mais passadas de modelo. Estes
# números são o contrato usado por backend/agente_web.py e backend/pensador.py.
#
# `ciclos_autonomia`: quantas vezes o Art pode se autoavaliar e CONTINUAR o
# próprio trabalho (pesquisar o que falta e refazer a resposta) até o pedido
# estar solucionado. `segundos_autonomia`: teto de tempo dessa persistência,
# para nunca virar um laço infinito.
_ORCAMENTOS = {
    1: {'rodadas_pesquisa': 1, 'max_fontes': 3, 'max_paginas': 4, 'chars': 7000,
        'consultas_extra': 0, 'passadas_ia': 2, 'max_paginas_interacao': 1,
        'ciclos_autonomia': 0, 'segundos_autonomia': 0, 'passadas_autonomia': 0},
    2: {'rodadas_pesquisa': 1, 'max_fontes': 4, 'max_paginas': 6, 'chars': 9000,
        'consultas_extra': 1, 'passadas_ia': 2, 'max_paginas_interacao': 1,
        'ciclos_autonomia': 0, 'segundos_autonomia': 0, 'passadas_autonomia': 0},
    3: {'rodadas_pesquisa': 2, 'max_fontes': 6, 'max_paginas': 8, 'chars': 12000,
        'consultas_extra': 2, 'passadas_ia': 4, 'max_paginas_interacao': 2,
        'ciclos_autonomia': 1, 'segundos_autonomia': 150, 'passadas_autonomia': 2},
    4: {'rodadas_pesquisa': 3, 'max_fontes': 9, 'max_paginas': 12, 'chars': 16000,
        'consultas_extra': 3, 'passadas_ia': 6, 'max_paginas_interacao': 3,
        'ciclos_autonomia': 2, 'segundos_autonomia': 300, 'passadas_autonomia': 4},
    5: {'rodadas_pesquisa': 4, 'max_fontes': 12, 'max_paginas': 16, 'chars': 20000,
        'consultas_extra': 4, 'passadas_ia': 10, 'max_paginas_interacao': 4,
        'ciclos_autonomia': 6, 'segundos_autonomia': 720, 'passadas_autonomia': 12},
}


def orcamento_por_nivel(nivel: int) -> dict:
    """Quanto de pesquisa e de IA o nível compra. Nunca chama modelo."""
    try:
        nivel = int(nivel)
    except (TypeError, ValueError):
        nivel = 3
    nivel = max(1, min(5, nivel))
    return dict(_ORCAMENTOS[nivel])


def nivel_manual(modo) -> int:
    """Traduz o modo da conversa em nível fixo. `None` = automático."""
    texto = str(modo or 'auto').strip().lower()
    if texto in ('auto', 'automatico', 'automático', ''):
        return None
    if texto.isdigit() and 1 <= int(texto) <= 5:
        return int(texto)
    return {'rapida': 2, 'rapido': 2, 'padrao': 3, 'normal': 3,
            'profunda': 5, 'profundo': 5}.get(texto)


def modo_valido(modo) -> str:
    """Normaliza o modo de esforço vindo da interface: 'auto' ou '1'..'5'."""
    nivel = nivel_manual(modo)
    return 'auto' if nivel is None else str(nivel)


def reavaliar(plano: dict, achados: dict | None = None) -> dict:
    """Autoavaliação no MEIO da requisição (custo zero).

    Depois de ler as primeiras páginas, o Art olha o que conseguiu e decide se o
    esforço inicial foi suficiente: poucas fontes, lacunas explícitas ou termos
    centrais ausentes justificam subir o nível e gastar mais rodadas. Também
    decide parar cedo quando a pesquisa já está sólida, para não queimar tempo.
    """
    plano = plano or {}
    nivel = int(plano.get('nivel') or 3)
    if plano.get('manual'):
        return {'nivel': nivel, 'mudou': False, 'motivos': [],
                'continuar_pesquisa': False, 'motivo': 'esforço fixado pela conversa'}
    achados = achados or {}
    fontes = int(achados.get('fontes') or achados.get('total_fontes') or 0)
    lacunas = [str(x) for x in (achados.get('lacunas') or []) if str(x).strip()]
    confianca = str(achados.get('confianca') or '').lower()
    termos_ausentes = int(achados.get('termos_ausentes') or 0)

    motivos = []
    continuar = False
    if fontes == 0:
        motivos.append('nenhuma fonte foi lida')
        continuar = nivel < 5
    elif fontes < 3:
        motivos.append('só {} fonte(s) utilizável(is)'.format(fontes))
        continuar = nivel < 5
    if termos_ausentes >= 2:
        motivos.append('termos centrais do pedido não apareceram nas fontes')
        continuar = nivel < 5
    if any('nenhuma página' in l or 'termo ausente' in l for l in lacunas):
        continuar = nivel < 5
        motivos.append('a própria pesquisa declarou lacuna')
    if lacunas:
        continuar = continuar or (nivel < 4 and fontes < 4)

    if fontes >= 6 and confianca in ('alta', 'media') and not lacunas:
        return {'nivel': nivel, 'mudou': False, 'motivos': ['pesquisa já está sólida'],
                'continuar_pesquisa': False, 'motivo': 'contexto suficiente'}

    novo = nivel
    if continuar:
        novo = min(5, nivel + 1)
    return {
        'nivel': novo,
        'mudou': novo != nivel,
        'motivos': motivos,
        'continuar_pesquisa': continuar,
        'motivo': '; '.join(motivos[:2]) if motivos else 'sem necessidade de mais rodadas',
    }


def diagnosticar(mensagem: str, historico=None, modo: str = 'auto',
                 nivel_forcado=None) -> dict:
    """Decide o esforço de raciocínio para `mensagem`. Nunca chama a IA."""
    mensagem = str(mensagem or '')
    sinais = _sinais(mensagem, historico)
    intencao = classificar_intencao(mensagem)
    modo = (modo or 'auto').strip().lower()
    forcado = nivel_manual(nivel_forcado if nivel_forcado is not None else modo)

    nivel, motivos = _nivel_por_sinais(sinais)

    # Conversa curta ou confirmação: responder direto é o certo.
    if intencao == 'conversa' and sinais['palavras'] <= 12:
        nivel = 1
        motivos = ['conversa curta: não vale gastar passadas extras']

    if not mensagem.strip():
        nivel = 1
        motivos = ['pedido vazio']

    if intencao in ('analitico', 'tecnico', 'decisao', 'risco'):
        nivel = max(nivel, 3)

    nivel = max(1, min(5, nivel))

    if forcado is not None:
        # Nível fixado pela conversa (ou por preferência): o Art NÃO se
        # autoavalia para cima nem para baixo enquanto isso estiver ativo.
        nivel = forcado
        motivos = ['esforço fixado em {}/5 pela conversa'.format(forcado)]
        if modo.startswith('profund'):
            motivos.append('profundidade forçada nas preferências')
        profundidade = 'rapida' if nivel <= 2 else ('padrao' if nivel == 3 else 'profunda')
    elif modo in _MODO_FORCADO:
        profundidade, piso = _MODO_FORCADO[modo]
        nivel = max(nivel, piso) if modo.startswith('profund') else nivel
        if modo.startswith('profund'):
            motivos = list(dict.fromkeys(motivos + ['profundidade forçada nas preferências']))
        else:
            profundidade = 'rapida' if nivel <= 2 else profundidade
    else:
        profundidade = 'rapida' if nivel <= 2 else ('padrao' if nivel == 3 else 'profunda')

    # Pesquisa: sensível ao tempo, ou quando o modelo não tem como saber.
    usar_pesquisa = bool(sinais['pesquisa_sugerida']) or intencao == 'factual' and sinais['pesquisa_sugerida'] > 0
    # Nível alto também compra pesquisa: decisões e riscos se beneficiam de fontes
    # reais, e é justamente o que o usuário espera ao pedir "profundo".
    if nivel >= 4 and intencao in ('decisao', 'analitico', 'factual', 'acao'):
        usar_pesquisa = True

    usar_rascunho = nivel >= 4
    usar_rethinking = nivel >= 3

    if not motivos:
        motivos = ['pedido direto, sem exigência extra de rigor']

    custo = {1: 'mínimo', 2: 'baixo', 3: 'médio', 4: 'alto', 5: 'máximo'}[nivel]
    orcamento = orcamento_por_nivel(nivel)
    explicacao = 'Nível {n} ({c}): {m}.'.format(
        n=nivel, c=custo, m='; '.join(motivos[:3]),
    )
    if usar_rascunho:
        explicacao += ' Vou rascunhar internamente, auditar o rascunho e só então responder.'
    elif usar_rethinking:
        explicacao += ' Vou auditar a resposta antes de enviar.'
    else:
        explicacao += ' Respondo direto, sem passada extra.'
    if usar_pesquisa:
        explicacao += ' Pesquisa: até {} rodada(s), {} página(s), {} fonte(s).'.format(
            orcamento['rodadas_pesquisa'], orcamento['max_paginas'], orcamento['max_fontes'])

    return {
        'nivel': nivel,
        'profundidade': profundidade,
        'intencao': intencao,
        'usar_pesquisa': bool(usar_pesquisa),
        'usar_rascunho': bool(usar_rascunho),
        'usar_rethinking': bool(usar_rethinking),
        'motivos': motivos,
        'sinais': sinais,
        'explicacao': explicacao,
        'custo': custo,
        'manual': forcado is not None,
        'nivel_forcado': forcado,
        'orcamento': orcamento,
        'palavras_chave': palavras_chave(mensagem),
    }


def resumo_prompt(plano: dict) -> str:
    """Versão compacta do plano para injetar no prompt do sistema."""
    if not plano:
        return ''
    linhas = [
        '[PLANO DE RACIOCÍNIO]',
        'Esforço decidido: nível {}/5 ({}) · profundidade {}.'.format(
            plano.get('nivel', 3), plano.get('custo', 'médio'), plano.get('profundidade', 'padrao')),
        'Intenção detectada: {}.'.format(plano.get('intencao', 'factual')),
    ]
    if plano.get('manual'):
        linhas.append('Esforço fixado pela conversa: não se autoavalie nem proponha mudar o nível.')
    if plano.get('motivos'):
        linhas.append('Por que: ' + '; '.join(plano['motivos'][:3]) + '.')
    if plano.get('usar_pesquisa'):
        orc = plano.get('orcamento') or orcamento_por_nivel(plano.get('nivel', 3))
        linhas.append('Pesquise de verdade: até {} rodada(s), {} página(s), {} fonte(s); refine a '
                      'consulta quando faltar informação.'.format(
                          orc.get('rodadas_pesquisa', 1), orc.get('max_paginas', 4),
                          orc.get('max_fontes', 3)))
    if plano.get('usar_rascunho'):
        linhas.append('Produza primeiro um rascunho honesto; a auditoria vem depois.')
    linhas.append('Regra: declare confiança e o que ainda está em aberto.')
    return '\n'.join(linhas)


def testar() -> dict:
    """Autoteste rápido e determinístico (usado pela suíte e pela UI)."""
    casos = {
        'oi, tudo bem?': 1,
        'Explique como funciona o TCP.': 3,
        'Compare PostgreSQL e MySQL para 50 mil usuários; preciso de riscos, '
        'trade-offs e recomendação final com prazo.': 5,
        'pense bem e analise a fundo a arquitetura deste projeto: riscos, '
        'alternativas, custo e como testar': 5,
    }
    resultados = []
    for texto, esperado in casos.items():
        plano = diagnosticar(texto)
        resultados.append({
            'texto': texto[:40],
            'nivel': plano['nivel'],
            'esperado': esperado,
            'ok': plano['nivel'] >= esperado - 1,
        })
    fixo = diagnosticar('compare opções e riscos para decidir', modo='2')
    manual_ok = fixo['nivel'] == 2 and fixo['manual'] is True
    orc = orcamento_por_nivel(4)
    orcamento_ok = orc['rodadas_pesquisa'] >= 3 and orc['max_paginas'] >= 12
    autonomo = diagnosticar('Compare PostgreSQL e MySQL com riscos e custo')
    ajuste = reavaliar(autonomo, {'fontes': 1, 'lacunas': ['apenas uma fonte utilizável'],
                                  'confianca': 'baixa'})
    reavaliar_ok = ajuste['continuar_pesquisa'] is True and ajuste['nivel'] >= autonomo['nivel']
    manual_parado = reavaliar(diagnosticar('compare opções com riscos', modo='2'),
                              {'fontes': 0, 'lacunas': ['nenhuma página textual recuperada']})
    manual_ok = manual_ok and manual_parado['continuar_pesquisa'] is False
    return {
        'ok': (all(r['ok'] for r in resultados)
               and manual_ok and orcamento_ok and reavaliar_ok),
        'casos': resultados,
        'nivel_fixo': fixo['nivel'],
        'orcamento_nivel_4': orc,
        'ajuste_para_cima': ajuste,
        'manual_nao_autoavalia': manual_parado,
    }


if __name__ == '__main__':
    import json
    print(json.dumps(diagnosticar('Compare PostgreSQL e MySQL para 50 mil usuários com riscos'),
                     ensure_ascii=False, indent=2))
