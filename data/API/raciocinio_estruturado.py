# -*- coding: utf-8 -*-
"""Raciocínio estruturado: ciclos explícitos de pensamento, auditoria e repensamento.

Fluxo recomendado (é o que o próprio Art executa):

    plano = iniciar('Devemos migrar o sistema?')
    auditoria = revisar(rascunho)
    if auditoria['veredito'] != 'pronto_para_responder':
        # reescrever atacando auditoria['perguntas_de_rethinking']
        auditoria = revisar(rascunho_v2)
    fechamento = encerrar(...)

Tudo aqui é heurística de linguagem: roda em microssegundos, sem modelo e sem
token. A pontuação mede *rigor aparente do texto*, não verdade — um texto pode
marcar 100 e estar factualmente errado. Por isso `revisar` devolve perguntas:
o valor está em obrigar a segunda passada, não em dar uma nota.
"""

from __future__ import annotations

import re

API_PROMPT = {
    'rascunho': 'Estrutura ciclos de pensamento e repensamento: gera um plano de raciocínio por fases, audita um texto em busca de atalhos cognitivos (generalização, falsa causalidade, hipótese apresentada como fato, ausência de fonte, de alternativas ou de incerteza declarada) e valida o fechamento da resposta.',
    'como_ativar': 'Chame iniciar() ao receber um problema não trivial; revisar() antes de enviar qualquer resposta analítica e novamente depois de reescrever; planejar_rethinking() para transformar a auditoria em instruções de reescrita; encerrar() como último passo. Gatilhos explícitos do usuário: pense bem, repense, revise, tem certeza, reflita, quero rigor, analise a fundo.',
    'formato_resposta': 'iniciar -> dict com problema, profundidade, pergunta_central, fases, perguntas_de_abertura, criterios_de_parada, gatilhos_de_rethinking e aviso. revisar -> dict com achados, contagem_por_tipo, pontuacao_rigor (0-100), perguntas_de_rethinking, veredito, volta_recomendada, resumo e recomendacoes. planejar_rethinking -> dict com instrucao e prompt. encerrar -> dict com pronto (bool), pendencias e resumo_checklist.',
    'como_interpretar': 'Achados são pistas, não provas: cada um traz termo, trecho e pergunta_de_rethinking. Use as perguntas como roteiro do segundo ciclo. pontuacao_rigor abaixo de 60 indica raciocínio frágil: não envie a resposta sem outra volta. veredito diferente de pronto_para_responder só pode ser ignorado se a limitação for declarada ao usuário. pronto=True em encerrar() só vale quando pendencias estiver vazio.',
}

# ---------------------------------------------------------------------------
# Padrões de atalho cognitivo
# ---------------------------------------------------------------------------

_PADROES = [
    {
        'tipo': 'generalizacao',
        'severidade': 'media',
        'regex': r'\b(sempre|nunca|todos|todas|nenhum|nenhuma|100%|qualquer um|jamais)\b',
        'pergunta': 'Esse absoluto resiste a um contraexemplo concreto? Qual é a exceção mais provável?',
    },
    {
        'tipo': 'certeza_sem_evidencia',
        'severidade': 'alta',
        'regex': r'\b(obviamente|claramente|[eé] evidente|evidentemente|sem d[uú]vida|com certeza|indiscut[ií]vel|comprovadamente|todo mundo sabe)\b',
        'pergunta': 'Que evidência específica sustenta essa afirmação? Sem ela, reformule como hipótese.',
    },
    {
        'tipo': 'hipotese_como_fato',
        'severidade': 'alta',
        'regex': r'\b(acho que|provavelmente|talvez|possivelmente|deve ser|imagino que|suponho|parece que|presumo)\b',
        'pergunta': 'Isso está sendo apresentado como fato? Marque como hipótese e diga o que a confirmaria.',
    },
    {
        'tipo': 'causalidade_fraca',
        'severidade': 'alta',
        'regex': r'\b(por causa disso|logo|portanto|consequentemente|isso prova|isso demonstra|resulta em)\b',
        'pergunta': 'Há mecanismo causal ou apenas correlação/sequência? Qual seria a terceira variável?',
    },
    {
        'tipo': 'exagero_ou_venda',
        'severidade': 'media',
        'regex': r'\b(revolucion[aá]rio|incr[ií]vel|perfeito|garantido|infal[ií]vel|definitivo|melhor do mundo|sem precedentes)\b',
        'pergunta': 'Troque o adjetivo por um número ou critério verificável. O que muda?',
    },
    {
        'tipo': 'atribuicao_vaga',
        'severidade': 'media',
        'regex': r'\b(especialistas dizem|estudos mostram|dizem que|pesquisas indicam|a ci[eê]ncia diz|fontes dizem)\b',
        'pergunta': 'Quem exatamente? Qual estudo, ano e amostra? Sem isso é boato com aparência de fonte.',
    },
    {
        'tipo': 'promessa_de_custo',
        'severidade': 'baixa',
        'regex': r'\b(r[áa]pido e f[áa]cil|sem esfor[cç]o|em minutos|nunca falha|zero risco|sem risco)\b',
        'pergunta': 'Qual é o custo real e o modo de falha? Prometa o que você sabe medir.',
    },
]

# Palavras que, logo antes do termo, invertem o sentido ("não é sempre", "nunca
# diga obviamente"). Evitam a maior parte dos falsos positivos.
_RE_NEGACAO = re.compile(r'\b(n[aã]o|nunca|jamais|sem|nem|evite|evitar|nunca diga)\b[^.!?]{0,14}$', re.I)

_FASES = {
    'rapida': [
        {'nome': 'enquadrar', 'objetivo': 'Nomear a pergunta real e o que seria uma boa resposta.', 'perguntas': ['Qual decisão ou entendimento isto destrava?', 'Que resposta seria inútil mesmo se correta?']},
        {'nome': 'testar', 'objetivo': 'Procurar a evidência que derrubaria a hipótese favorita.', 'perguntas': ['Qual dado me faria mudar de ideia?', 'Já vi isso funcionar em contexto diferente? Por quê?']},
        {'nome': 'decidir', 'objetivo': 'Fechar com confiança declarada e próximo passo.', 'perguntas': ['Qual a confiança (alta/média/baixa) e por quê?', 'É reversível? Então por que ainda não decidi?']},
    ],
    'padrao': [
        {'nome': 'enquadrar', 'objetivo': 'Separar a pergunta real da pergunta aparente.', 'perguntas': ['O que exatamente está sendo decidido ou explicado?', 'Que suposição estou assumindo sem perceber?']},
        {'nome': 'inventariar', 'objetivo': 'Separar fato, hipótese e incógnita.', 'perguntas': ['O que eu sei e posso comprovar?', 'O que eu acho mas não confirmei?', 'O que eu nem sei que não sei?']},
        {'nome': 'alternativas', 'objetivo': 'Gerar no mínimo três caminhos, incluindo não agir.', 'perguntas': ['Quais são as opções reais, não as óbvias?', 'O que acontece se eu não fizer nada?']},
        {'nome': 'testar', 'objetivo': 'Atacar a opção favorita antes de defendê-la.', 'perguntas': ['Qual evidência contradiz minha preferência?', 'Se isso der errado em 6 meses, qual terá sido a causa?']},
        {'nome': 'decidir', 'objetivo': 'Concluir com confiança, riscos e próximo passo.', 'perguntas': ['Qual critério decidiu a escolha?', 'É reversível? Quanto custa errar?', 'Quem faz o quê e até quando?']},
    ],
    'profunda': [
        {'nome': 'enquadrar', 'objetivo': 'Delimitar escopo, prazo e consequência da decisão.', 'perguntas': ['Qual a pergunta real?', 'Quem é afetado e o que ganha ou perde?']},
        {'nome': 'inventariar', 'objetivo': 'Listar fatos, hipóteses e incógnitas com fonte de cada um.', 'perguntas': ['O que é fato verificado e onde está a fonte?', 'O que é hipótese?', 'Qual informação ausente mudaria tudo?']},
        {'nome': 'alternativas', 'objetivo': 'Ampliar o espaço de soluções antes de convergir.', 'perguntas': ['Quais são as três melhores opções?', 'Existe uma quarta que ninguém propôs?']},
        {'nome': 'adversarial', 'objetivo': 'Advogado do diabo: defender a opção rejeitada.', 'perguntas': ['Qual o argumento mais forte contra minha preferência?', 'Quem discordaria de mim e por que estaria certo?']},
        {'nome': 'premortem', 'objetivo': 'Imaginar a falha consumada e reconstruir a causa.', 'perguntas': ['Se isso fracassar em 12 meses, o que aconteceu?', 'Qual sinal de alerta eu deveria monitorar?']},
        {'nome': 'decidir', 'objetivo': 'Escolher com critério explícito e confiança declarada.', 'perguntas': ['Qual critério pesou mais?', 'Qual o custo de errar e a reversibilidade?']},
        {'nome': 'registrar', 'objetivo': 'Guardar o raciocínio para revisão futura.', 'perguntas': ['O que eu acreditava hoje e pode estar errado?', 'Quando e como vou reavaliar?']},
    ],
}

_RE_FONTE = r'https?://\S+|segundo\s|de acordo com\s|fonte:|relat[oó]rio|dados de|estudo de|per\s+[A-Z]'
_RE_ALTERNATIVA = r'\b(alternativa|op[cç][aã]o|em vez de|por outro lado|versus|vs\.?|em contraste|por[eé]m|entretanto|j[aá] que)\b'
_RE_DECISAO = r'\b(decid\w*|escolh\w*|recomend\w*|deve\w*|vou|conv[eé]m|sugiro|prefiro)\b'
_RE_INCERTEZA = r'\b(confian[cç]a|incerteza|incerto|estimo|hip[oó]tese|n[aã]o tenho certeza|n[aã]o sei|provavelmente|ainda em aberto|n[aã]o confirmado)\b'

_RE_BLOCO_CODIGO = re.compile(r'```[\s\S]*?```|`[^`\n]+`')
_RE_URL_TEXTO = re.compile(r'https?://\S+')

_LIMITE_ACHADOS = 14


# ---------------------------------------------------------------------------
# Utilidades de texto
# ---------------------------------------------------------------------------

def _sem_ruido(texto: str) -> str:
    """Remove código e URLs: neles, 'sempre' ou 'logo' não são atalhos cognitivos."""
    limpo = _RE_BLOCO_CODIGO.sub(' [código] ', texto or '')
    return _RE_URL_TEXTO.sub(' [fonte] ', limpo)


def _frase_em_volta(texto: str, inicio: int, fim: int, folga: int = 70) -> str:
    """Recorta a frase que contém o trecho, para o achado fazer sentido."""
    ini_frase = max(texto.rfind('.', 0, inicio), texto.rfind('\n', 0, inicio),
                    texto.rfind('!', 0, inicio), texto.rfind('?', 0, inicio))
    fim_frase_candidatos = [p for p in (
        texto.find('.', fim), texto.find('\n', fim), texto.find('!', fim), texto.find('?', fim)
    ) if p != -1]
    fim_frase = min(fim_frase_candidatos) + 1 if fim_frase_candidatos else len(texto)
    trecho = texto[ini_frase + 1:fim_frase].strip()
    if len(trecho) > folga * 2 + (fim - inicio):
        trecho = texto[max(0, inicio - folga):min(len(texto), fim + folga)].strip()
    trecho = re.sub(r'\s+', ' ', trecho)
    return trecho[:280]


def _negado(texto: str, inicio: int) -> bool:
    return bool(_RE_NEGACAO.search(texto[max(0, inicio - 24):inicio]))


def _pergunta_central(problema: str) -> str:
    texto = (problema or '').strip()
    if not texto:
        return 'Qual é a pergunta que, se respondida, resolve isto?'
    achado = re.search(r'[^.!?]*\?', texto)
    if achado and achado.group(0).strip():
        return achado.group(0).strip()[:300]
    return 'O que precisaria ser verdade para {}?'.format(texto[:220])


# ---------------------------------------------------------------------------
# Ciclo 1 — pensar
# ---------------------------------------------------------------------------

def iniciar(problema, contexto='', profundidade='padrao'):
    """Gera o plano do primeiro ciclo (pensar) com fases, perguntas e critérios de parada."""
    profundidade = str(profundidade or 'padrao').strip().lower()
    aviso = None
    if profundidade not in _FASES:
        aviso = "profundidade '{}' desconhecida; usando 'padrao'".format(profundidade)
        profundidade = 'padrao'

    return {
        'problema': problema,
        'contexto': contexto,
        'profundidade': profundidade,
        'pergunta_central': _pergunta_central(problema),
        'fases': _FASES[profundidade],
        'perguntas_de_abertura': [
            'O que eu sei de fato e o que estou supondo?',
            'Qual é a opção que eu não quero considerar, e por que não quero?',
            'Que evidência me faria mudar de ideia?',
            'Se eu tiver que explicar isso para alguém cético, o que falta?',
            'Qual é o custo de estar errado aqui?',
        ],
        'criterios_de_parada': [
            'Cada alternativa tem ao menos uma evidência contrária considerada.',
            'Há uma frase explícita declarando o nível de confiança e a razão dele.',
            'O próximo passo tem dono, ação e prazo.',
            'Nenhuma afirmação factual aparece sem fonte ou marca de estimativa.',
        ],
        'gatilhos_de_rethinking': [
            'Apareceu um absoluto (sempre, nunca, todos): procure o contraexemplo.',
            'Apareceu "obviamente" ou "claramente": há uma premissa escondida, explicite-a.',
            'Uma hipótese virou afirmação: marque e diga o que a testaria.',
            'Não há nenhuma fonte no texto: ou cite, ou declare estimativa.',
            'Só existe uma opção na mesa: faltam alternativas.',
            'Você mudou de opinião durante a escrita: diga isso ao usuário.',
        ],
        'aviso': aviso,
    }


# ---------------------------------------------------------------------------
# Ciclo 2 — repensar
# ---------------------------------------------------------------------------

def _achados_por_padrao(texto: str) -> list:
    """Varre o texto com os padrões linguísticos de atalho cognitivo."""
    achados = []
    vistos = set()
    for padrao in _PADROES:
        for achado in re.finditer(padrao['regex'], texto, re.IGNORECASE):
            termo = achado.group(0)
            chave = (padrao['tipo'], termo.lower())
            if chave in vistos:
                continue
            if _negado(texto, achado.start()):
                continue
            vistos.add(chave)
            achados.append({
                'tipo': padrao['tipo'],
                'severidade': padrao['severidade'],
                'termo': termo,
                'trecho': _frase_em_volta(texto, achado.start(), achado.end()),
                'pergunta_de_rethinking': padrao['pergunta'],
            })
    return achados


def _resumo_inicio(texto: str) -> str:
    return re.sub(r'\s+', ' ', texto[:90]).strip()


def _achados_estruturais(texto: str, problema='') -> list:
    """Detecta lacunas de estrutura: sem fonte, sem alternativa, sem incerteza."""
    achados = []
    if len(texto) < 220:
        return achados
    resumo = _resumo_inicio(texto)

    if not re.search(_RE_FONTE, texto, re.IGNORECASE):
        achados.append({
            'tipo': 'ausencia_de_fonte',
            'severidade': 'media',
            'termo': '',
            'trecho': resumo,
            'pergunta_de_rethinking': 'Qual é a fonte concreta disto? Se não houver, diga que é estimativa.',
        })

    if re.search(_RE_DECISAO, texto, re.IGNORECASE) and not re.search(_RE_ALTERNATIVA, texto, re.IGNORECASE):
        achados.append({
            'tipo': 'ausencia_de_alternativa',
            'severidade': 'media',
            'termo': '',
            'trecho': resumo,
            'pergunta_de_rethinking': 'Quais eram as outras opções, inclusive não fazer nada? Por que esta venceu?',
        })

    if not re.search(_RE_INCERTEZA, texto, re.IGNORECASE):
        achados.append({
            'tipo': 'ausencia_de_incerteza_declarada',
            'severidade': 'baixa',
            'termo': '',
            'trecho': resumo,
            'pergunta_de_rethinking': 'Qual é sua confiança e o que ainda está incerto? Declare explicitamente.',
        })

    return achados


def _pontuar(achados: list, texto: str) -> int:
    """Pontuação heurística de rigor linguístico (0-100). Não mede verdade."""
    pesos = {'alta': 16, 'media': 9, 'baixa': 4}
    vistos = set()
    nota = 100
    for achado in achados:
        if achado['tipo'] in vistos:
            continue
        vistos.add(achado['tipo'])
        nota -= pesos.get(achado['severidade'], 7)
    if re.search(_RE_FONTE, texto, re.IGNORECASE):
        nota += 8
    if re.search(_RE_INCERTEZA, texto, re.IGNORECASE):
        nota += 6
    if re.search(_RE_ALTERNATIVA, texto, re.IGNORECASE):
        nota += 6
    # Texto curto não tem espaço para tudo: não punir duas vezes.
    if len(texto) < 400:
        nota += 4
    return max(0, min(100, nota))


def revisar(texto, problema='', max_perguntas=5):
    """Auditoria do segundo ciclo (repensar): achados, pontuação e veredito."""
    texto = str(texto or '')
    analisavel = _sem_ruido(texto)
    achados = _achados_por_padrao(analisavel) + _achados_estruturais(analisavel, problema)

    ordem = {'alta': 0, 'media': 1, 'baixa': 2}
    achados.sort(key=lambda item: ordem.get(item['severidade'], 3))
    achados = achados[:_LIMITE_ACHADOS]

    contagem = {}
    for achado in achados:
        contagem[achado['tipo']] = contagem.get(achado['tipo'], 0) + 1

    perguntas, vistas = [], set()
    for achado in achados:
        pergunta = achado['pergunta_de_rethinking']
        if pergunta not in vistas:
            vistas.add(pergunta)
            perguntas.append(pergunta)
    try:
        limite = int(max_perguntas)
    except (TypeError, ValueError):
        limite = 5
    if limite > 0:
        perguntas = perguntas[:limite]

    pontuacao = _pontuar(achados, analisavel)
    if pontuacao >= 75:
        veredito, volta = 'pronto_para_responder', 0
    elif pontuacao >= 55:
        veredito, volta = 'precisa_de_mais_uma_volta', 1
    else:
        veredito, volta = 'raciocinio_fragil', 2

    altas = sum(1 for a in achados if a['severidade'] == 'alta')
    if not achados:
        resumo = 'Nenhum atalho cognitivo evidente: texto direto, com fonte e incerteza declarada.'
    else:
        resumo = '{n} achado(s), {a} de severidade alta. Rigor {p}/100.'.format(
            n=len(achados), a=altas, p=pontuacao)

    recomendacoes = []
    if veredito != 'pronto_para_responder':
        for achado in achados[:3]:
            if achado['severidade'] in ('alta', 'media'):
                recomendacoes.append(
                    'Reescreva o trecho "{}…" respondendo: {}'.format(
                        achado['trecho'][:60], achado['pergunta_de_rethinking']))

    return {
        'achados': achados,
        'contagem_por_tipo': contagem,
        'pontuacao_rigor': pontuacao,
        'perguntas_de_rethinking': perguntas,
        'veredito': veredito,
        'volta_recomendada': volta,
        'resumo': resumo,
        'recomendacoes': recomendacoes,
        'achados_altos': altas,
    }


def planejar_rethinking(auditoria: dict, problema='') -> dict:
    """Transforma a auditoria em instruções prontas para a reescrita."""
    auditoria = auditoria or {}
    perguntas = auditoria.get('perguntas_de_rethinking') or []
    achados = auditoria.get('achados') or []

    linhas = ['AUDITORIA DO RASCUNHO (segunda passada obrigatória):']
    if auditoria.get('resumo'):
        linhas.append('- ' + str(auditoria['resumo']))
    if perguntas:
        linhas.append('Responda mentalmente, uma a uma, antes de reescrever:')
        linhas.extend('  {}. {}'.format(i + 1, p) for i, p in enumerate(perguntas))
    if achados:
        linhas.append('Trechos que precisam de conserto:')
        for achado in achados[:6]:
            trecho = (achado.get('trecho') or '').strip()
            if trecho:
                linhas.append('  - [{}] "{}…"'.format(achado.get('tipo'), trecho[:100]))
    linhas.append(
        'Regra: não mencione este processo ao usuário. Corrija o conteúdo, '
        'declare a confiança e o que continua em aberto.'
    )
    return {
        'instrucao': 'reescrever_atacando_a_auditoria',
        'prompt': '\n'.join(linhas),
        'veredito': auditoria.get('veredito', ''),
        'pontuacao_rigor': auditoria.get('pontuacao_rigor', 0),
    }


def comparar_auditorias(antes: dict, depois: dict) -> dict:
    """Mostra se a reescrita realmente melhorou (ou só ficou mais bonita)."""
    antes = antes or {}
    depois = depois or {}
    a = int(antes.get('pontuacao_rigor') or 0)
    b = int(depois.get('pontuacao_rigor') or 0)
    delta = b - a
    if delta > 5:
        tendencia = 'melhorou'
    elif delta < -5:
        tendencia = 'piorou'
    else:
        tendencia = 'estavel'
    return {
        'antes': a,
        'depois': b,
        'delta': delta,
        'tendencia': tendencia,
        'veredito_final': depois.get('veredito', ''),
        'justificativa': 'Rigor passou de {a} para {b} ({d:+d}): {t}.'.format(a=a, b=b, d=delta, t=tendencia),
    }


# ---------------------------------------------------------------------------
# Fechamento
# ---------------------------------------------------------------------------

def encerrar(problema, conclusao, confianca='media', evidencias=None, riscos=None,
             proximo_passo='', alternativas_consideradas=None):
    """Checklist de fechamento: devolve pronto=True apenas sem pendências."""
    evidencias = list(evidencias or [])
    riscos = list(riscos or [])
    alternativas = list(alternativas_consideradas or [])
    confianca = str(confianca or '').strip().lower().replace('média', 'media')

    pendencias = []
    checklist = []

    ok_conclusao = isinstance(conclusao, str) and len(conclusao.strip()) >= 25
    checklist.append({'item': 'conclusao explicita', 'ok': ok_conclusao})
    if not ok_conclusao:
        pendencias.append('conclusão curta ou vazia: escreva em uma frase o que você conclui e por quê')

    ok_confianca = confianca in ('alta', 'media', 'baixa')
    checklist.append({'item': 'confianca declarada', 'ok': ok_confianca})
    if not ok_confianca:
        pendencias.append('confiança inválida: use alta, media ou baixa')

    ok_evidencia = bool(evidencias) or confianca != 'alta'
    checklist.append({'item': 'evidencia sustenta a confianca', 'ok': ok_evidencia})
    if not ok_evidencia:
        pendencias.append('informe ao menos uma evidência para sustentar confiança alta')

    ok_riscos = bool(riscos)
    checklist.append({'item': 'riscos listados', 'ok': ok_riscos})
    if not ok_riscos:
        pendencias.append('liste ao menos um risco ou o que pode dar errado')

    ok_proximo = isinstance(proximo_passo, str) and len(proximo_passo.strip()) >= 5
    checklist.append({'item': 'proximo passo concreto', 'ok': ok_proximo})
    if not ok_proximo:
        pendencias.append('defina o próximo passo concreto, com dono ou data')

    ok_alternativas = len(alternativas) >= 2
    checklist.append({'item': 'alternativas consideradas', 'ok': ok_alternativas})
    if not ok_alternativas:
        pendencias.append('registre ao menos duas alternativas consideradas, incluindo não fazer nada')

    return {
        'problema': problema,
        'pronto': not pendencias,
        'pendencias': pendencias,
        'resumo_checklist': checklist,
        'confianca': confianca,
    }


def testar() -> dict:
    """Autoteste determinístico das três funções principais."""
    plano = iniciar('Devemos migrar o cadastro?', profundidade='padrao')
    fraco = revisar('Obviamente todos sempre preferem migrar, portanto isso prova que é melhor.')
    bom = revisar(
        'Segundo o relatório interno de março, 62% dos usuários usam o cadastro antigo. '
        'A alternativa de migrar tudo tem risco de treinamento; por outro lado, manter '
        'custa mais manutenção. Minha confiança é média porque ainda não temos o custo '
        'de treinamento medido. Recomendo um piloto de duas semanas antes de decidir.'
    )
    fechamento = encerrar(
        problema='Devemos migrar o cadastro?',
        conclusao='Recomendo piloto de duas semanas antes de decidir a migração completa.',
        confianca='media',
        evidencias=['relatório interno de março'],
        riscos=['custo de treinamento não medido'],
        proximo_passo='Agendar piloto com dez usuários até sexta.',
        alternativas_consideradas=['manter sistema atual', 'migrar tudo'],
    )
    comparacao = comparar_auditorias(fraco, bom)
    return {
        'ok': (len(plano['fases']) == 5
               and fraco['pontuacao_rigor'] < bom['pontuacao_rigor']
               and fechamento['pronto'] is True
               and comparacao['tendencia'] == 'melhorou'),
        'fraco': fraco['pontuacao_rigor'],
        'bom': bom['pontuacao_rigor'],
        'fases': len(plano['fases']),
        'pronto': fechamento['pronto'],
    }


if __name__ == '__main__':
    import json
    print(json.dumps(testar(), ensure_ascii=False, indent=2))
