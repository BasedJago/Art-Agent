# -*- coding: utf-8 -*-
"""Pesquisa autônoma do Art: múltiplas rodadas de HTTP puro + interação rara.

O fluxo é guiado pelo **esforço** (nível 1 a 5):

1. a primeira rodada usa `pesquisa_avancada` (HTTP puro, sem Chromium) para
   descobrir links e baixar o texto das páginas;
2. o resultado é auditado: poucas fontes, domínios repetidos, termos da
   consulta ausentes e páginas vazias viram *lacunas*;
3. novas consultas são derivadas (heurística própria + opcionalmente um
   callback da IA) e a pesquisa continua até o orçamento do nível, até a
   confiança ficar alta sem lacunas, ou até não haver mais páginas/caracteres;
4. o Chromium **só** entra quando uma página rendeu pouco e `precisa_interacao`
   detecta login/captcha/cookies/JavaScript (e somente em nível >= 3). Aí ele
   usa `backend.navegador.interagir` — screenshot, OCR e clique de mouse — e
   relê o HTML depois da interação.

Nada aqui levanta exceção para o chamador: falha vira ``status`` + ``lacunas``
+ ``diagnostico``. Leitura comum de página nunca abre Chromium; isso mantém a
pesquisa rápida e leve.
"""

from __future__ import annotations

import re
import time
import unicodedata
import urllib.parse

from backend import navegador

try:  # data/API já está no sys.path quando o app importa este módulo
    import pesquisa_avancada
except ImportError:  # pragma: no cover - importação fora do app (testes)
    from backend import paths
    paths.configurar_importacao()
    import pesquisa_avancada


# ---------------------------------------------------------------------------
# Orçamento por nível de esforço
# ---------------------------------------------------------------------------

_ORCAMENTOS = {
    1: {'rodadas': 1, 'max_fontes': 3, 'max_paginas': 4, 'chars': 7000},
    2: {'rodadas': 1, 'max_fontes': 4, 'max_paginas': 6, 'chars': 9000},
    3: {'rodadas': 2, 'max_fontes': 6, 'max_paginas': 8, 'chars': 12000},
    4: {'rodadas': 3, 'max_fontes': 9, 'max_paginas': 12, 'chars': 16000},
    5: {'rodadas': 4, 'max_fontes': 12, 'max_paginas': 16, 'chars': 20000},
}


def _normalizar_nivel(nivel) -> int:
    """Converte ``auto``/strings/None em um nível inteiro de 1 a 5."""
    if isinstance(nivel, str):
        limpo = nivel.strip().lower()
        if limpo in ('auto', 'automático', 'automatico', ''):
            return 3
        try:
            nivel = int(limpo)
        except ValueError:
            return 3
    try:
        numero = int(nivel)
    except (TypeError, ValueError):
        return 3
    return max(1, min(5, numero))


def orcamento(nivel: int) -> dict:
    """Orçamento do nível: rodadas, fontes, páginas e caracteres."""
    return dict(_ORCAMENTOS[_normalizar_nivel(nivel)])


# ---------------------------------------------------------------------------
# Sinais de interação (login, captcha, cookies, JavaScript)
# ---------------------------------------------------------------------------

_SINAIS_CAPTCHA = (
    'captcha', 'recaptcha', 'hcaptcha', 'cloudflare', 'checking your browser',
    'verify you are human', 'verifique se você é humano', 'verifique se voce e humano',
    'unusual traffic', 'are you a robot', 'não é um robô', 'nao e um robo',
    'press and hold', 'cf-challenge', 'challenge-platform',
)
_SINAIS_LOGIN = (
    'faça login', 'faca login', 'fazer login', 'entre para continuar',
    'entrar para continuar', 'sign in to continue', 'log in to continue',
    'login required', 'iniciar sessão', 'iniciar sessao', 'acesse sua conta',
)
_SINAIS_COOKIES = (
    'aceitar cookies', 'aceitar todos', 'aceito', 'concordo', 'accept cookies',
    'accept all', 'cookie consent', 'usamos cookies', 'este site usa cookies',
    'utilizamos cookies', 'gerenciar cookies', 'consentimento de cookies',
    'we use cookies', 'privacy preferences',
)
_SINAIS_JS = (
    'enable javascript', 'enable js', 'javascript is required', 'javascript is disabled',
    'javascript must be enabled', 'requires javascript', 'turn on javascript',
    'ative o javascript', 'habilite o javascript', 'javascript desativado',
    'precisa de javascript', 'necessário javascript', 'necessario javascript',
    'noscript', 'loading...', 'carregando...',
)


def precisa_interacao(html_texto: str, texto_extraido: str) -> bool:
    """A página pede interação humana (login/captcha/cookies) ou depende de JS?

    Só responde ``True`` quando a página **também** rendeu pouco texto: um
    artigo longo com um banner de cookies no topo não precisa de Chromium.
    """
    texto = (texto_extraido or '').strip()
    html_baixo = (html_texto or '').lower()
    if not html_baixo:
        return False
    if any(sinal in html_baixo for sinal in _SINAIS_CAPTCHA):
        return True
    if len(texto) >= 1500:
        return False
    if len(texto) < 700 and any(sinal in html_baixo for sinal in _SINAIS_COOKIES):
        return True
    if len(texto) < 700 and any(sinal in html_baixo for sinal in _SINAIS_LOGIN):
        return True
    if len(texto) < 250 and any(sinal in html_baixo for sinal in _SINAIS_JS):
        return True
    if len(texto) < 120 and ('<script' in html_baixo or '<app-root' in html_baixo
                             or '<div id="root"' in html_baixo
                             or '<div id="app"' in html_baixo):
        return True
    return False


def _acoes_interacao(html_texto: str, consulta: str = '') -> list:
    """Monta a lista de ações de navegador para destravar a página."""
    baixo = (html_texto or '').lower()
    candidatos = []
    if any(sinal in baixo for sinal in _SINAIS_COOKIES) or 'cookie' in baixo:
        candidatos += ['Aceitar todos', 'Aceitar tudo', 'Aceito', 'Accept all',
                       'Concordo', 'Entendi', 'OK']
    if any(sinal in baixo for sinal in _SINAIS_LOGIN):
        candidatos += ['Continuar', 'Continuar sem login', 'Entrar', 'Continuar como visitante']
    if any(sinal in baixo for sinal in _SINAIS_CAPTCHA):
        candidatos += ['Verificar', 'Continuar']
    candidatos += ['Continuar', 'Ver mais', 'Mostrar mais', 'Carregar mais',
                   'Read more', 'Load more', 'Fechar', 'Close']
    # Cada tentativa de clique custa OCR; limita bem para não travar a pesquisa.
    rotulos, vistos = [], set()
    for rotulo in candidatos:
        chave = rotulo.lower()
        if chave in vistos:
            continue
        vistos.add(chave)
        rotulos.append(rotulo)
        if len(rotulos) >= 3:
            break
    acoes = [{'tipo': 'esperar', 'segundos': 0.8}]
    for rotulo in rotulos:
        acoes.append({'tipo': 'clicar_texto', 'texto': rotulo, 'usar_ocr': True, 'indice': 0})
    acoes += [
        {'tipo': 'esperar', 'segundos': 0.6},
        {'tipo': 'rolar', 'vezes': 2},
        {'tipo': 'esperar', 'segundos': 1.0},
        {'tipo': 'ler'},
    ]
    return acoes


# ---------------------------------------------------------------------------
# Apoio a texto/termos
# ---------------------------------------------------------------------------

_RE_TERMO = re.compile(r'[0-9a-zà-ú]{3,}')
_PARADAS = {
    'que', 'como', 'para', 'com', 'melhor', 'mais', 'qual', 'quais', 'onde',
    'quando', 'porque', 'sobre', 'dos', 'das', 'uma', 'nao', 'não', 'ser',
    'tem', 'ter', 'pelo', 'pela', 'isso', 'esse', 'essa', 'este', 'esta',
    'the', 'and', 'for', 'are', 'was', 'with', 'from', 'por', 'uma',
}


def _sem_acento(texto: str) -> str:
    normalizado = unicodedata.normalize('NFKD', str(texto or ''))
    return ''.join(c for c in normalizado if not unicodedata.combining(c))


def _termos(consulta: str) -> list:
    return [t for t in _RE_TERMO.findall(_sem_acento(consulta or '').lower())
            if t not in _PARADAS]


def _dominio(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url or '').netloc.lower()
    except ValueError:
        return ''


def _canonica(url: str) -> str:
    try:
        return pesquisa_avancada.url_canonica(url or '')
    except Exception:  # noqa: BLE001
        return (url or '').strip().lower()


# ---------------------------------------------------------------------------
# Progresso, atividade e capturas (para a interface)
# ---------------------------------------------------------------------------

def _segundos(inicio: float) -> float:
    return round(time.time() - inicio, 2)


def _progresso(ao_progresso, dados: dict) -> None:
    if not ao_progresso:
        return
    try:
        ao_progresso(dict(dados))
    except Exception:  # noqa: BLE001 - aviso de progresso é opcional
        pass


def _registrar_atividade(atividade, url: str, capturas: list, ao_capturar=None) -> None:
    if atividade is None:
        return
    quadros = [q for q in (capturas or []) if isinstance(q, dict)]
    atividade['url'] = url or atividade.get('url') or ''
    lista = atividade.setdefault('quadros', [])
    lista.extend(quadros)
    if len(lista) > 10:
        del lista[:-10]
    atividade['paginas'] = int(atividade.get('paginas') or 0) + 1
    atividade['atualizado'] = time.time()
    atividade['ativo'] = True
    if ao_capturar:
        try:
            ao_capturar(atividade)
        except Exception:  # noqa: BLE001 - callback opcional
            pass


# ---------------------------------------------------------------------------
# Fontes, lacunas e confiança
# ---------------------------------------------------------------------------

def _fonte_de_item(item: dict, rodada: int) -> dict:
    url = item.get('url') or ''
    conteudo = item.get('conteudo') or item.get('content') or ''
    titulo = item.get('titulo') or item.get('title') or url
    return {
        'title': str(titulo)[:240],
        'url': str(url),
        'content': str(conteudo),
        'chars': len(str(conteudo)),
        'reach': int(item.get('relevancia') or item.get('reach') or 0),
        'relevance': int(item.get('relevancia') or 0),
        'domain': item.get('dominio') or _dominio(url),
        'round': rodada,
        'rendered': bool(item.get('renderizado')),
        'error': '',
    }


def _fonte_interagida(url: str, artigo: dict, rodada: int) -> dict:
    texto = artigo.get('texto') or ''
    titulo = artigo.get('titulo') or url
    return {
        'title': str(titulo)[:240],
        'url': str(url),
        'content': str(texto),
        'chars': len(texto),
        'reach': 50,
        'relevance': 50,
        'domain': _dominio(url),
        'round': rodada,
        'rendered': True,
        'interagido': True,
        'error': '',
    }


def _avaliar_lacunas(fontes: list, consulta: str, parcial: dict, orc: dict) -> list:
    """Descobre o que faltou na rodada (para gerar novas consultas)."""
    lacunas = []
    if not fontes:
        lacunas.append('nenhuma página textual recuperada')
        motor = (parcial.get('diagnostico') or {}).get('motor_usado')
        if not motor:
            lacunas.append('nenhum motor de busca devolveu links')
        return lacunas
    if len(fontes) < 2:
        lacunas.append('apenas uma fonte utilizável')
    dominios = {f.get('domain') for f in fontes if f.get('domain')}
    if len(dominios) < min(3, len(fontes)):
        lacunas.append('poucos domínios distintos')
    total_chars = sum(int(f.get('chars') or len(f.get('content') or '')) for f in fontes)
    if total_chars < min(1500, int(orc.get('chars') or 12000) // 4):
        lacunas.append('conteúdo total abaixo do esperado')
    termos = [t for t in _termos(consulta) if len(t) >= 4]
    base_texto = ' '.join(
        _sem_acento((f.get('title') or '') + ' ' + (f.get('content') or '')).lower()
        for f in fontes
    )
    ausentes = [t for t in termos if t not in base_texto][:4]
    if ausentes:
        lacunas.append('termos ausentes: ' + ', '.join(ausentes))
    return lacunas


def _calcular_confianca(fontes: list, lacunas: list, orc: dict) -> str:
    total = len(fontes)
    chars = sum(int(f.get('chars') or len(f.get('content') or '')) for f in fontes)
    dominios = len({f.get('domain') for f in fontes if f.get('domain')})
    if total == 0:
        return 'baixa'
    if (total >= 4 and dominios >= 3 and not lacunas
            and chars >= min(4000, max(1500, int(orc.get('chars') or 12000) // 2))):
        return 'alta'
    if total >= 2 and chars >= 1200:
        return 'media'
    if total >= 1 and chars >= 600:
        return 'media'
    return 'baixa'


def _resumo_do_lido(fontes: list, limite: int = 2500) -> str:
    """Resumo textual do que já foi lido (para pedir consultas novas à IA)."""
    partes = []
    for fonte in fontes or []:
        texto = ' '.join(str(fonte.get('content') or '').split())
        if not texto:
            continue
        partes.append('- {} ({}): {}'.format(
            fonte.get('title') or fonte.get('url') or '?',
            fonte.get('url') or '',
            texto[:300],
        ))
        if len('\n'.join(partes)) > limite:
            break
    return '\n'.join(partes)[:limite]


def _proxima_consulta(consulta: str, feitas: list, lacunas: list, fontes: list,
                      nivel: int, gerar_consultas=None, historico=None) -> str:
    """Heurística + callback opcional (somente nível >= 3), sem repetir consulta.

    O callback é chamado como ``gerar_consultas(consulta, resumo, lacunas)`` —
    ``resumo`` é um texto curto do que já foi lido e ``lacunas`` é a lista de
    strings do que faltou. Aceita também callbacks de 2/1 argumentos.
    """
    candidatas = []
    if nivel >= 3 and callable(gerar_consultas):
        resumo = _resumo_do_lido(fontes)
        try:
            extra = gerar_consultas(consulta, resumo, list(lacunas))
        except TypeError:
            try:
                extra = gerar_consultas(consulta, list(lacunas), list(fontes))
            except TypeError:
                try:
                    extra = gerar_consultas(consulta)
                except Exception:  # noqa: BLE001 - callback da IA é opcional
                    extra = []
            except Exception:  # noqa: BLE001
                extra = []
        except Exception:  # noqa: BLE001
            extra = []
        if isinstance(extra, str):
            extra = [extra]
        for item in list(extra or [])[:3]:
            if isinstance(item, str) and item.strip():
                candidatas.append(item.strip())
    for lacuna in lacunas:
        if lacuna.startswith('termos ausentes:'):
            termos = lacuna.split(':', 1)[1].strip()
            if termos:
                candidatas.append('{} {}'.format(consulta, termos))
    if any('domínios' in lacuna for lacuna in lacunas):
        candidatas.append(consulta + ' análise completa e dados')
    candidatas += [
        consulta + ' explicação detalhada',
        consulta + ' perguntas frequentes',
        consulta + ' dados atualizados',
    ]
    # Histórico recente como dica de contexto (usa só a última pergunta do usuário).
    for mensagem in reversed(list(historico or [])):
        if isinstance(mensagem, dict) and mensagem.get('role') == 'user':
            anterior = str(mensagem.get('content') or '').strip()
            if anterior and anterior.lower() != consulta.lower() and len(anterior) <= 120:
                candidatas.append('{} {}'.format(consulta, anterior))
            break
    feitas_norm = {_sem_acento(c).lower().strip() for c in feitas}
    for candidata in candidatas:
        candidata = ' '.join(candidata.split())
        if not candidata or len(candidata) > 220:
            continue
        if _sem_acento(candidata).lower().strip() in feitas_norm:
            continue
        return candidata
    return ''


# ---------------------------------------------------------------------------
# Interação com navegador (rara e cara: só quando a página exige)
# ---------------------------------------------------------------------------

def _interagir_pagina(url: str, parcial: dict, consulta: str, nivel: int,
                      orc: dict, timeout: int, diagnostico: dict,
                      atividade=None, ao_capturar=None) -> dict:
    """Interage com uma página fraca e devolve a fonte melhorada (ou None)."""
    if not navegador.pronto():
        return {'fonte': None, 'capturas': [], 'interagiu': False,
                'aviso': 'Chromium não instalado'}
    try:
        html = pesquisa_avancada._baixar_pagina(url, timeout)
    except Exception as exc:  # noqa: BLE001
        return {'fonte': None, 'capturas': [], 'interagiu': False,
                'aviso': 'não foi possível baixar: {}'.format(str(exc)[:160])}
    artigo = pesquisa_avancada.extrair_artigo(html)
    if not precisa_interacao(html, artigo.get('texto')):
        return {'fonte': None, 'capturas': [], 'interagiu': False,
                'aviso': 'não precisa de interação'}
    acoes = _acoes_interacao(html, consulta)
    vinte = max(20, min(60, int(timeout) * 2))
    dados = navegador.interagir(url=url, acoes=acoes, timeout=vinte, capturar=True)
    capturas = list(dados.get('capturas') or [])
    _registrar_atividade(atividade, url, capturas, ao_capturar)
    for quadro in capturas:
        if isinstance(quadro, dict):
            diagnostico.setdefault('interacao', []).append({
                'rodada': None, 'url': url, 'quadro': quadro.get('id'), 'rotulo': quadro.get('rotulo')})
    html_novo = dados.get('html') or ''
    fonte = None
    if html_novo:
        artigo_novo = pesquisa_avancada.extrair_artigo(html_novo)
        if artigo_novo.get('chars', 0) > artigo.get('chars', 0) + 150:
            fonte = _fonte_interagida(url, artigo_novo, 0)
    return {
        'fonte': fonte,
        'capturas': capturas,
        'interagiu': True,
        'acoes': dados.get('acoes') or [],
        'erros': dados.get('erros') or [],
        'aviso': '',
    }


def _interagir_busca(consulta: str, nivel: int, timeout: int, diagnostico: dict,
                     atividade=None, ao_capturar=None) -> dict:
    """Último recurso: abrir o buscador no navegador quando os motores bloquearam."""
    if not navegador.pronto():
        return {'fontes': [], 'capturas': [], 'interagiu': False,
                'aviso': 'Chromium não instalado'}
    motores = (
        'https://html.duckduckgo.com/html/?q=',
        'https://www.bing.com/search?q=',
    )
    url_motor = motores[0] + urllib.parse.quote_plus(consulta)
    acoes = [
        {'tipo': 'esperar', 'segundos': 1.0},
        {'tipo': 'rolar', 'vezes': 1},
        {'tipo': 'esperar', 'segundos': 0.8},
        {'tipo': 'ler'},
    ]
    vinte = max(20, min(60, int(timeout) * 2))
    dados = navegador.interagir(url=url_motor, acoes=acoes, timeout=vinte, capturar=True)
    capturas = list(dados.get('capturas') or [])
    _registrar_atividade(atividade, url_motor, capturas, ao_capturar)
    html = dados.get('html') or ''
    fontes = []
    if html:
        links = pesquisa_avancada._links_por_ancoras(html)[:4]
        for link in links:
            if len(fontes) >= 2:
                break
            try:
                pagina = pesquisa_avancada._baixar_pagina(link['url'], timeout)
                artigo = pesquisa_avancada.extrair_artigo(pagina)
            except Exception:  # noqa: BLE001
                continue
            if artigo.get('chars', 0) < 220:
                continue
            fonte = _fonte_interagida(link['url'], artigo, 0)
            fonte['title'] = artigo.get('titulo') or link.get('titulo') or link['url']
            fontes.append(fonte)
    return {'fontes': fontes, 'capturas': capturas, 'interagiu': True,
            'acoes': dados.get('acoes') or [], 'aviso': ''}


# ---------------------------------------------------------------------------
# Contexto citável para a IA
# ---------------------------------------------------------------------------

def montar_contexto(fontes, consulta, orcamento) -> str:
    """Markdown citável ``[Fonte N]`` com lacunas. Nunca levanta."""
    try:
        fontes = [f for f in (fontes or [])
                  if isinstance(f, dict) and not f.get('error')
                  and str(f.get('content') or '').strip()]
        orc = orcamento or {}
        limite = int(orc.get('chars') or 12000)
        linhas = [
            '[CONTEXTO DE PESQUISA — use como única fonte de fatos externos]',
            'Consulta: {}'.format(consulta or '(não informada)'),
            '',
        ]
        if not fontes:
            linhas.append(
                'Nenhuma página pôde ser lida. Não invente fatos: diga que a pesquisa '
                'falhou e ofereça responder com conhecimento próprio, deixando claro '
                'que não foi verificado.'
            )
            return '\n'.join(linhas)
        usado = 0
        for indice, fonte in enumerate(fontes, start=1):
            espaco = limite - usado
            if espaco <= 300:
                break
            texto = str(fonte.get('content') or '')[:espaco]
            usado += len(texto)
            linhas.append(
                '[Fonte {n}] {titulo}\nURL: {url}\n\n{texto}'.format(
                    n=indice,
                    titulo=(fonte.get('title') or fonte.get('url') or '?')[:200],
                    url=fonte.get('url') or '',
                    texto=texto,
                )
            )
            linhas.append('')
        confianca = _calcular_confianca(fontes, list(orc.get('lacunas') or []), orc)
        linhas.append('[CONFIABILIDADE DA PESQUISA]')
        linhas.append('Nível: {}. Fontes utilizáveis: {}.'.format(confianca, len(fontes)))
        lacunas = [str(l) for l in (orc.get('lacunas') or []) if l]
        if lacunas:
            linhas.append('Lacunas: ' + '; '.join(lacunas) + '.')
        linhas.append(
            'Cite as URLs acima. Se algo não estiver no contexto, diga que não encontrou.'
        )
        return '\n'.join(linhas)
    except Exception as exc:  # noqa: BLE001
        return '[CONTEXTO DE PESQUISA INDISPONÍVEL] {}: {}'.format(
            type(exc).__name__, str(exc)[:200])


# ---------------------------------------------------------------------------
# Entrada principal
# ---------------------------------------------------------------------------

def _vazio(consulta: str, nivel: int, inicio: float, status: str = 'vazio',
           motivo: str = '') -> dict:
    orc = orcamento(nivel)
    avisos = [motivo] if motivo else []
    return {
        'consulta': consulta, 'fontes': [], 'contexto': '',
        'rodadas': [], 'total_rodadas': 0, 'paginas': 0, 'buscas': 0,
        'confianca': 'baixa', 'lacunas': [motivo] if motivo else [],
        'interacoes': [], 'total_interacoes': 0, 'capturas': [],
        'diagnostico': {'nivel': nivel, 'orcamento': orc, 'consultas': [],
                        'engines': [], 'avisos': avisos, 'interacao': []},
        'segundos': _segundos(inicio), 'status': status,
    }


def pesquisar(consulta, nivel=3, historico=None, gerar_consultas=None,
              permitir_interacao=True, atividade=None, ao_capturar=None,
              ao_progresso=None, timeout=12) -> dict:
    """Pesquisa autônoma multi-rodada guiada pelo esforço. Nunca levanta.

    Retorno: ``{'consulta', 'fontes', 'contexto', 'rodadas', 'total_rodadas',
    'paginas', 'buscas', 'confianca', 'lacunas', 'interacoes', 'capturas',
    'diagnostico', 'segundos', 'status'}``.

    ``fontes``: lista de ``{'title','url','content','chars','reach',
    'relevance','domain','round','rendered','error'}``.
    ``interacoes``: lista de registros ``{'rodada','url','ok','capturas',
    'acoes','erros'}`` (``total_interacoes`` é a contagem).
    ``rodadas``: ``{'numero','consulta','novas_fontes','total_fontes',
    'lacunas','segundos'}``.
    """
    inicio = time.time()
    nivel_n = _normalizar_nivel(nivel)
    orc = orcamento(nivel_n)
    consulta = ' '.join(str(consulta or '').split())
    if not consulta:
        return _vazio(consulta, nivel_n, inicio, status='erro', motivo='consulta vazia')

    fontes, vistos_url, por_dominio = [], set(), {}
    interagidos = set()
    buscas, paginas, interacoes, capturas = 0, 0, [], []
    rodadas_info, consultas_feitas = [], []
    lacunas = []
    chars_total = 0
    ultimo_status = 'vazio'
    diagnostico = {
        'nivel': nivel_n, 'orcamento': dict(orc), 'consultas': [],
        'engines': [], 'avisos': [], 'interacao': [],
    }
    if atividade is not None:
        atividade.setdefault('quadros', [])
        atividade['consulta'] = consulta
        atividade['ativo'] = True
        atividade['atualizado'] = time.time()
    _progresso(ao_progresso, {
        'etapa': 'iniciando', 'consulta': consulta, 'nivel': nivel_n,
        'orcamento': dict(orc), 'segundos': _segundos(inicio),
    })

    try:
        for numero in range(1, int(orc['rodadas']) + 1):
            if numero == 1:
                consulta_rodada = consulta
            else:
                consulta_rodada = _proxima_consulta(
                    consulta, consultas_feitas, lacunas, fontes, nivel_n,
                    gerar_consultas, historico,
                )
                if not consulta_rodada:
                    diagnostico['avisos'].append('sem novas consultas para a rodada {}'.format(numero))
                    break
            if _sem_acento(consulta_rodada).lower() in {
                    _sem_acento(c).lower() for c in consultas_feitas}:
                break
            consultas_feitas.append(consulta_rodada)
            diagnostico['consultas'].append(consulta_rodada)

            restantes_fontes = int(orc['max_fontes']) - len(fontes)
            restantes_paginas = int(orc['max_paginas']) - paginas
            if restantes_fontes <= 0 or restantes_paginas <= 0:
                break
            alvo_fontes = max(2, min(restantes_fontes, restantes_paginas))

            _progresso(ao_progresso, {
                'etapa': 'pesquisando', 'rodada': numero, 'consulta': consulta_rodada,
                'fontes': len(fontes), 'paginas': paginas, 'buscas': buscas,
                'segundos': _segundos(inicio),
            })
            try:
                parcial = pesquisa_avancada.pesquisar(
                    consulta_rodada,
                    max_fontes=alvo_fontes,
                    max_chars_por_fonte=4000,
                    max_chars_total=int(orc['chars']),
                    timeout=int(timeout),
                )
            except Exception as exc:  # noqa: BLE001 - uma rodada que falha não para tudo
                diagnostico['avisos'].append('rodada {}: {}: {}'.format(
                    numero, type(exc).__name__, str(exc)[:200]))
                rodadas_info.append({
                    'numero': numero, 'consulta': consulta_rodada, 'novas_fontes': 0,
                    'total_fontes': len(fontes), 'lacunas': ['falha de rede'],
                    'segundos': _segundos(inicio),
                })
                if numero >= int(orc['rodadas']):
                    break
                continue

            buscas += 1
            ultimo_status = parcial.get('status') or 'vazio'
            diagnostico['engines'].append({
                'rodada': numero, 'consulta': consulta_rodada,
                'engines': (parcial.get('diagnostico') or {}).get('engines') or [],
            })
            paginas += int((parcial.get('diagnostico') or {}).get('urls_tentadas') or 0)
            novas = 0
            for item in parcial.get('resultados') or []:
                if item.get('erro'):
                    continue
                url = item.get('url') or ''
                if not url:
                    continue
                canon = _canonica(url)
                if canon in vistos_url:
                    continue
                dominio = item.get('dominio') or _dominio(url)
                if por_dominio.get(dominio, 0) >= 2:
                    continue
                fonte = _fonte_de_item(item, numero)
                if not fonte['content'].strip():
                    continue
                vistos_url.add(canon)
                por_dominio[dominio] = por_dominio.get(dominio, 0) + 1
                fontes.append(fonte)
                chars_total += len(fonte['content'])
                novas += 1
                if len(fontes) >= int(orc['max_fontes']):
                    break

            # Interação: só em nível >= 3, só para páginas que pedem, e só se
            # ainda há orçamento. Ninguém abre Chromium para ler página comum.
            interagiu_rodada = False
            if (permitir_interacao and nivel_n >= 3 and navegador.pronto()
                    and len(fontes) < int(orc['max_fontes'])
                    and paginas < int(orc['max_paginas'])):
                candidatos = []
                for falha in parcial.get('falhas') or []:
                    if falha.get('url'):
                        candidatos.append(falha['url'])
                for item in parcial.get('resultados') or []:
                    if len(str(item.get('conteudo') or '')) < 400 and item.get('url'):
                        candidatos.append(item['url'])
                vistos_cand = set()
                for url_cand in candidatos[:3]:
                    canon_cand = _canonica(url_cand)
                    if canon_cand in vistos_cand or canon_cand in interagidos:
                        continue
                    vistos_cand.add(canon_cand)
                    interagidos.add(canon_cand)
                    resultado_int = _interagir_pagina(
                        url_cand, parcial, consulta, nivel_n, orc, timeout,
                        diagnostico, atividade, ao_capturar,
                    )
                    if resultado_int.get('interagiu'):
                        interacoes.append({
                            'rodada': numero, 'url': url_cand,
                            'ok': bool(resultado_int.get('fonte')),
                            'capturas': [q.get('id') for q in (resultado_int.get('capturas') or [])
                                         if isinstance(q, dict)],
                            'acoes': [
                                {'acao': a.get('acao'), 'ok': bool(a.get('ok')),
                                 'ocr': bool(a.get('ocr'))}
                                for a in (resultado_int.get('acoes') or [])[:8]
                            ],
                            'erros': [str(e)[:160] for e in (resultado_int.get('erros') or [])[:3]],
                        })
                        interagiu_rodada = True
                    capturas.extend(resultado_int.get('capturas') or [])
                    fonte_nova = resultado_int.get('fonte')
                    if fonte_nova:
                        fonte_nova['round'] = numero
                        # Se a página fraca já estava na lista, substitui pelo
                        # texto completo em vez de duplicar a fonte.
                        substituiu = False
                        for indice_fonte, fonte_existente in enumerate(fontes):
                            if _canonica(fonte_existente.get('url')) == canon_cand:
                                chars_total -= int(fonte_existente.get('chars') or 0)
                                fonte_nova['round'] = fonte_existente.get('round') or numero
                                fontes[indice_fonte] = fonte_nova
                                chars_total += fonte_nova['chars']
                                substituiu = True
                                break
                        if not substituiu:
                            DOM = _dominio(url_cand)
                            vistos_url.add(canon_cand)
                            por_dominio[DOM] = por_dominio.get(DOM, 0) + 1
                            fontes.append(fonte_nova)
                            chars_total += fonte_nova['chars']
                            novas += 1
                        break
                    erros_int = resultado_int.get('erros') or []
                    if erros_int:
                        diagnostico['avisos'].append('interação {}: {}'.format(
                            url_cand, str(erros_int[0])[:200]))

            # Sem nenhuma fonte e motor bloqueado: tento o buscador no browser.
            if (not fontes and permitir_interacao and nivel_n >= 3
                    and navegador.pronto()):
                resultado_busca = _interagir_busca(
                    consulta_rodada, nivel_n, timeout, diagnostico, atividade, ao_capturar,
                )
                if resultado_busca.get('interagiu'):
                    interacoes.append({
                        'rodada': numero, 'url': 'https://html.duckduckgo.com/',
                        'buscador': True,
                        'ok': bool(resultado_busca.get('fontes')),
                        'capturas': [q.get('id') for q in (resultado_busca.get('capturas') or [])
                                     if isinstance(q, dict)],
                        'acoes': [
                            {'acao': a.get('acao'), 'ok': bool(a.get('ok')),
                             'ocr': bool(a.get('ocr'))}
                            for a in (resultado_busca.get('acoes') or [])[:8]
                        ],
                        'erros': [],
                    })
                    interagiu_rodada = True
                capturas.extend(resultado_busca.get('capturas') or [])
                for fonte_busca in resultado_busca.get('fontes') or []:
                    canon = _canonica(fonte_busca['url'])
                    if canon in vistos_url:
                        continue
                    vistos_url.add(canon)
                    fonte_busca['round'] = numero
                    fontes.append(fonte_busca)
                    chars_total += fonte_busca['chars']
                    novas += 1
                if resultado_busca.get('aviso'):
                    diagnostico['avisos'].append(str(resultado_busca['aviso'])[:200])

            lacunas = _avaliar_lacunas(fontes, consulta, parcial, orc)
            if interagiu_rodada:
                # Depois de vencer a barreira, a página vale como fonte e o
                # julgamento de lacunas é refeito com o texto novo.
                lacunas = _avaliar_lacunas(fontes, consulta, parcial, orc)
            confianca = _calcular_confianca(fontes, lacunas, orc)
            rodadas_info.append({
                'numero': numero, 'consulta': consulta_rodada, 'novas_fontes': novas,
                'total_fontes': len(fontes), 'lacunas': list(lacunas),
                'confianca': confianca, 'segundos': _segundos(inicio),
            })
            _progresso(ao_progresso, {
                'etapa': 'rodada_concluida', 'rodada': numero,
                'consulta': consulta_rodada, 'novas_fontes': novas,
                'fontes': len(fontes), 'paginas': paginas, 'buscas': buscas,
                'confianca': confianca, 'lacunas': list(lacunas),
                'segundos': _segundos(inicio),
            })
            if confianca == 'alta' and not lacunas:
                break
            if len(fontes) >= int(orc['max_fontes']):
                break
            if paginas >= int(orc['max_paginas']):
                diagnostico['avisos'].append('orçamento de páginas atingido')
                break
            if chars_total >= int(orc['chars']):
                diagnostico['avisos'].append('orçamento de caracteres atingido')
                break
    except Exception as exc:  # noqa: BLE001 - pesquisa autônoma nunca derruba
        diagnostico['avisos'].append('{}: {}'.format(type(exc).__name__, str(exc)[:300]))
    finally:
        if atividade is not None:
            atividade['ativo'] = False
            atividade['atualizado'] = time.time()

    if not lacunas and fontes:
        lacunas = _avaliar_lacunas(fontes, consulta, {'diagnostico': {}}, orc)
    confianca = _calcular_confianca(fontes, lacunas, orc)
    status = 'ok' if fontes else (ultimo_status or 'vazio')
    if not fontes and status == 'ok':
        status = 'vazio'
    orc_contexto = dict(orc, lacunas=list(lacunas))
    contexto = montar_contexto(fontes, consulta, orc_contexto)
    segundos = _segundos(inicio)
    _progresso(ao_progresso, {
        'etapa': 'concluida', 'consulta': consulta, 'fontes': len(fontes),
        'paginas': paginas, 'buscas': buscas, 'confianca': confianca,
        'lacunas': list(lacunas), 'segundos': segundos, 'status': status,
    })
    return {
        'consulta': consulta,
        'fontes': fontes,
        'contexto': contexto,
        'rodadas': rodadas_info,
        'total_rodadas': len(rodadas_info),
        'paginas': paginas,
        'buscas': buscas,
        'confianca': confianca,
        'lacunas': list(lacunas),
        'interacoes': interacoes,
        'total_interacoes': len(interacoes),
        'capturas': [c for c in capturas if isinstance(c, dict)],
        'diagnostico': diagnostico,
        'segundos': segundos,
        'status': status,
    }


# ---------------------------------------------------------------------------
# Autoteste (offline: não depende de rede)
# ---------------------------------------------------------------------------

def testar() -> dict:
    """Autoteste offline do orçamento, dos sinais e do contexto."""
    inicio = time.time()
    try:
        esperado = {
            1: {'rodadas': 1, 'max_fontes': 3, 'max_paginas': 4, 'chars': 7000},
            2: {'rodadas': 1, 'max_fontes': 4, 'max_paginas': 6, 'chars': 9000},
            3: {'rodadas': 2, 'max_fontes': 6, 'max_paginas': 8, 'chars': 12000},
            4: {'rodadas': 3, 'max_fontes': 9, 'max_paginas': 12, 'chars': 16000},
            5: {'rodadas': 4, 'max_fontes': 12, 'max_paginas': 16, 'chars': 20000},
        }
        orcamentos = {n: orcamento(n) for n in range(1, 6)}
        fontes_exemplo = [{
            'title': 'Exemplo', 'url': 'https://exemplo.com/a', 'content': 'x' * 800,
            'chars': 800, 'domain': 'exemplo.com', 'error': '',
        }, {
            'title': 'Outro', 'url': 'https://outro.org/b', 'content': 'y' * 800,
            'chars': 800, 'domain': 'outro.org', 'error': '',
        }]
        contexto = montar_contexto(fontes_exemplo, 'teste', dict(orcamento(3), lacunas=['teste']))
        checks = {
            'orcamentos': orcamentos == esperado,
            'nivel_clamp': orcamento(0) == esperado[1] and orcamento(99) == esperado[5],
            'nivel_auto': orcamento('auto') == esperado[3],
            'captcha': precisa_interacao(
                '<html><body>checking your browser... captcha</body></html>', 'curto'),
            'cookies_curto': precisa_interacao(
                '<html><body><div>Usamos cookies. Aceitar cookies?</div></body></html>', 'pouco'),
            'artigo_longo': not precisa_interacao(
                '<html><body>aceitar cookies</body></html>', 'texto ' * 400),
            'js_curto': precisa_interacao('<html><script>app()</script></html>', ''),
            'contexto_fonte': '[Fonte 1]' in contexto and '[Fonte 2]' in contexto,
            'contexto_lacuna': 'Lacunas:' in contexto,
            'contexto_vazio': 'Nenhuma página pôde ser lida' in montar_contexto([], 'x', orcamento(1)),
            'dominio': _dominio('https://www.exemplo.com/a?b=1') == 'www.exemplo.com',
        }
        return {
            'ok': all(checks.values()),
            'checks': checks,
            'orcamentos': orcamentos,
            'navegador_pronto': bool(navegador.pronto()),
            'segundos': _segundos(inicio),
        }
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'erro': '{}: {}'.format(type(exc).__name__, str(exc)[:300]),
                'segundos': _segundos(inicio)}


if __name__ == '__main__':
    import json
    print(json.dumps(testar(), ensure_ascii=False, indent=2))
