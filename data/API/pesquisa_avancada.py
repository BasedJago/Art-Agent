# -*- coding: utf-8 -*-
"""Pesquisa na internet: motores com fallback, extração de artigo e Markdown.

Camada puramente textual (sem dependências externas). Ela faz três coisas bem:

1. **Achar links** — vários motores em cascata, cada um com seu parser, mais
   Wikipédia para fatos enciclopédicos. Quando um bloqueia, o próximo assume.
2. **Extrair o artigo** — em vez de arrancar todas as tags e devolver um
   mosaico de menu, escolhe o bloco principal (article/main), converte para
   texto legível e corta o boilerplate do topo e do rodapé.
3. **Virar Markdown** — preserva títulos, listas e links, que é o formato que
   o modelo entende melhor e mais barato.

O navegador próprio (backend/navegador.py) entra como reforço opcional em
`backend/pesquisa.py`; aqui não há dependência dele.
"""

from __future__ import annotations

import html as _html
import re
import time
import urllib.parse
import urllib.request

API_PROMPT = {
    'rascunho': 'Busca na internet com cascata de motores (DuckDuckGo HTML/Lite, Bing, Mojeek, Startpage, Searx, Wikipédia), extração do bloco principal do artigo, conversão para Markdown, deduplicação por URL canônica, limite por domínio e ranking por relevância.',
    'como_ativar': 'Chame pesquisar(consulta, max_fontes) para uma consulta ou pesquisar_varias([q1, q2]) para várias. Para só descobrir links use apenas_links(consulta). A extração isolada de uma URL é extrair_artigo(html) e html_para_markdown(html).',
    'formato_resposta': 'pesquisar -> dict(consulta, resultados[{titulo,url,dominio,conteudo,markdown,chars,relevancia,erro}], falhas[], total_fontes, chars_totais, truncado, confianca, lacunas[], diagnostico{engines,motor_usado,...}, status, erro). apenas_links -> dict(consulta, links[], engines[]).',
    'como_interpretar': 'Use apenas itens com erro=None e cite url como fonte. Se total_fontes==0, leia diagnostico.engines: status bloqueado ou erro significa falha de ferramenta, não ausência de informação — relate a falha e não invente conteúdo. relevancia (0-100) é aderência textual, não qualidade editorial.',
}

_CABECALHOS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'pt-BR,pt;q=0.9,en;q=0.8',
    'Accept-Encoding': 'identity',
}

_ASPAS = chr(34) + chr(39)

# ---------------------------------------------------------------------------
# Regex de apoio
# ---------------------------------------------------------------------------

_RE_COMENTARIO = re.compile(r'<!--.*?-->', re.S)
_RE_DECLARACAO = re.compile(r'<![^>]*>|<\?[^>]*\?>', re.S)
_RE_TITULO = re.compile(r'(?is)<title[^>]*>(.*?)</title>')
_RE_META_DESC = re.compile(
    r'(?is)<meta[^>]+name=["\']?(?:description|twitter:description)["\']?[^>]+content=["\']([^"\']{20,400})')
_RE_META_OG = re.compile(
    r'(?is)<meta[^>]+property=["\']?og:(?:description|title)["\']?[^>]+content=["\']([^"\']{5,400})')
_RE_CHARSET = re.compile(r'charset=["' + _ASPAS + r']?([\w.-]+)', re.I)
_RE_TERMO = re.compile(r'[0-9a-zà-ú]{3,}')
_RE_ARTICLE = re.compile(r'(?is)<(article|main)\b[^>]*>(.*?)</\1\s*>')
_RE_TOKEN = re.compile(r'<(/?)([a-zA-Z][a-zA-Z0-9]*)((?:"[^"]*"|\'[^\']*\'|[^>"\'])*)>')
_RE_ANCORA = re.compile(r'(?is)<a\b[^>]*href\s*=\s*["\']?([^"\'\s>]+)["\']?[^>]*>(.*?)</a>')
_RE_HREF = re.compile(r'(?i)href\s*=\s*["\']?([^"\'\s>]+)')

_RUIDO = {
    'script', 'style', 'noscript', 'svg', 'template', 'iframe', 'nav', 'header',
    'footer', 'aside', 'form', 'menu', 'select', 'button', 'canvas',
    'video', 'audio', 'object', 'embed', 'dialog',
}
_BLOCO = {
    'p', 'div', 'section', 'article', 'main', 'li', 'tr', 'blockquote', 'pre',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'dd', 'dt', 'figcaption', 'table',
}
_TITULOS = {'h1': 1, 'h2': 2, 'h3': 3, 'h4': 4, 'h5': 5, 'h6': 6}

_PARADAS = {
    'que', 'como', 'para', 'com', 'melhor', 'mais', 'qual', 'quais', 'onde',
    'quando', 'porque', 'sobre', 'dos', 'das', 'uma', 'nao', 'não', 'ser',
    'tem', 'ter', 'pelo', 'pela', 'isso', 'esse', 'essa', 'este', 'esta',
    'the', 'and', 'for', 'are', 'was', 'with', 'from',
}
_PARAMS_LIXO = ('utm_', 'fbclid', 'gclid', 'spm', 'mc_cid', 'mc_eid', 'igshid',
                'ref_src', 'gclsrc', 'ref_', 'source=')

_DOMINIOS_MOTOR = (
    'duckduckgo.com', 'bing.com', 'microsoft.com', 'google.', 'yandex.',
    'baidu.com', 'w3.org', 'mojeek.com', 'brave.com', 'startpage.com',
    'searx', 'wikipedia.org/wiki/Especial', 'schema.org', 'creativecommons.org',
)

_MOTORES = ('ddg_html', 'ddg_lite', 'bing', 'mojeek', 'brave', 'searx', 'wikipedia')

_SEARX_INSTANCIAS = (
    'https://searx.be',
    'https://search.bus-hit.me',
    'https://priv.au',
)


# ---------------------------------------------------------------------------
# Limpeza e texto
# ---------------------------------------------------------------------------

def _decodificar(texto: str) -> str:
    return _html.unescape(texto or '')


def _colapsar(texto: str) -> str:
    texto = re.sub(r'[ \t\r\f\v\u00a0]+', ' ', texto or '')
    texto = re.sub(r' *\n *', '\n', texto)
    return re.sub(r'\n{3,}', '\n\n', texto).strip()


def titulo_da_pagina(html_texto: str) -> str:
    """Título do `<title>`, limpo."""
    m = _RE_TITULO.search(html_texto or '')
    if not m:
        return ''
    return _colapsar(_decodificar(re.sub(r'<[^>]+>', ' ', m.group(1))))[:300]


def descricao_da_pagina(html_texto: str) -> str:
    """Descrição do meta description/og:description."""
    for regex in (_RE_META_DESC, _RE_META_OG):
        m = regex.search(html_texto or '')
        if m:
            return _colapsar(_decodificar(m.group(1)))[:600]
    return ''


class _Walker:
    """Percorre o HTML mantendo a estrutura útil (títulos, listas, links)."""

    def __init__(self, markdown: bool = False):
        self.markdown = markdown
        self.partes = []
        self.pular_ate = 0
        self.bloco_atual = []
        self.lista_aberta = False
        self.ultimo_link = ''
        self._pre = False

    def _registrar_texto(self, texto: str) -> None:
        if self.pular_ate:
            return
        texto = _decodificar(texto)
        if not texto.strip():
            self.bloco_atual.append(' ' if texto else '')
            return
        self.bloco_atual.append(re.sub(r'\s+', ' ', texto))

    def _fechar_bloco(self) -> None:
        texto = _colapsar(''.join(self.bloco_atual))
        self.bloco_atual = []
        if not texto:
            return
        if len(texto) <= 2 and not self.markdown:
            return
        self.partes.append(texto)

    def processar(self, html_texto: str) -> str:
        html_texto = _RE_DECLARACAO.sub(' ', _RE_COMENTARIO.sub(' ', html_texto or ''))
        posicao = 0
        profundidade_titulo = None
        for token in _RE_TOKEN.finditer(html_texto):
            self._registrar_texto(html_texto[posicao:token.start()])
            posicao = token.end()
            fechando = token.group(1) == '/'
            tag = token.group(2).lower()

            if tag in _RUIDO:
                if fechando:
                    if self.pular_ate:
                        self.pular_ate -= 1
                else:
                    self.pular_ate += 1
                continue

            if tag == 'br':
                self._fechar_bloco() if not self.markdown else self.bloco_atual.append('\n')
                continue

            if tag in _TITULOS:
                if not fechando:
                    self._fechar_bloco()
                    profundidade_titulo = _TITULOS[tag]
                else:
                    nivel = profundidade_titulo or _TITULOS[tag]
                    texto = _colapsar(''.join(self.bloco_atual))
                    self.bloco_atual = []
                    if texto:
                        self.partes.append(
                            ('#' * int(nivel) + ' ' + texto) if self.markdown else texto)
                    profundidade_titulo = None
                continue

            if tag == 'li':
                self._fechar_bloco()
                if not fechando:
                    self.lista_aberta = True
                continue

            if tag in _BLOCO or tag in ('ul', 'ol'):
                self._fechar_bloco()
                if tag == 'pre':
                    self._pre = not fechando
        self._registrar_texto(html_texto[posicao:])
        self._fechar_bloco()
        return _colapsar('\n'.join(self.partes))


def limpar_html(texto: str, max_chars=None) -> str:
    """Remove scripts, menus, rodapés e tags, preservando texto legível."""
    if not texto:
        return ''
    saida = _Walker(markdown=False).processar(texto)
    return saida[:max_chars] if max_chars else saida


def html_para_markdown(html_texto: str) -> str:
    """Converte HTML em Markdown simples, preservando títulos, listas e links."""
    if not html_texto:
        return ''
    markdown = _Walker(markdown=True).processar(html_texto)
    # Links: [texto](href) para âncoras com texto útil.
    def _link(match):
        href = _decodificar(match.group(1)).strip()
        texto = _colapsar(_decodificar(re.sub(r'<[^>]+>', ' ', match.group(2))))
        if not texto or not href.lower().startswith(('http', '/')) or len(texto) < 3:
            return texto
        return '[{}]({})'.format(texto, urllib.parse.urljoin('', href))

    markdown = _RE_ANCORA.sub(_link, markdown)
    markdown = re.sub(r'\n{3,}', '\n\n', markdown)
    return markdown.strip()


def _remover_boilerplate(texto: str) -> str:
    """Corta o miolo de navegação do começo e do fim de uma página."""
    linhas = [linha.strip() for linha in (texto or '').split('\n')]
    linhas = [linha for linha in linhas if linha]

    def curta_demais(indice: int) -> bool:
        linha = linhas[indice]
        if len(linha) > 90:
            return False
        return bool(re.fullmatch(r'[\w\s|·•/&+\-–—»]{1,90}', linha or '-'))

    inicio = 0
    while inicio < len(linhas) - 6 and curta_demais(inicio):
        inicio += 1
    fim = len(linhas)
    while fim > 6 and fim - 1 > inicio + 4 and curta_demais(fim - 1):
        fim -= 1
    recorte = linhas[inicio:fim]
    return '\n'.join(recorte) if len('\n'.join(recorte)) > 200 else '\n'.join(linhas)


def extrair_artigo(html_texto: str) -> dict:
    """Extrai o conteúdo principal de uma página, com título e descrição."""
    if not html_texto:
        return {'titulo': '', 'descricao': '', 'texto': '', 'chars': 0}
    titulo = titulo_da_pagina(html_texto)
    descricao = descricao_da_pagina(html_texto)

    completo = limpar_html(html_texto)
    candidato = ''
    melhor_len = 0
    for m in _RE_ARTICLE.finditer(html_texto):
        bloco = limpar_html(m.group(2))
        if len(bloco) > melhor_len:
            melhor_len = len(bloco)
            candidato = bloco

    # Só aceita article/main se ele realmente representar a página.
    if candidato and len(completo) > 0 and melhor_len >= max(500, int(len(completo) * 0.35)):
        texto = candidato
    else:
        texto = completo

    texto = _remover_boilerplate(texto)
    if descricao and len(descricao) > 80 and descricao not in texto:
        texto = descricao + '\n\n' + texto
    return {
        'titulo': titulo,
        'descricao': descricao,
        'texto': texto,
        'chars': len(texto),
    }


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

def url_canonica(url: str) -> str:
    """Normaliza a URL para deduplicação (sem utm, fragmento ou www)."""
    try:
        partes = urllib.parse.urlsplit((url or '').strip())
    except ValueError:
        return (url or '').strip()
    pares = []
    for chave, valor in urllib.parse.parse_qsl(partes.query, keep_blank_values=True):
        if chave.lower().startswith(_PARAMS_LIXO):
            continue
        pares.append((chave, valor))
    host = (partes.netloc or '').lower()
    if host.startswith('www.'):
        host = host[4:]
    caminho = (partes.path or '/').rstrip('/') or '/'
    return urllib.parse.urlunsplit((partes.scheme or 'https', host, caminho,
                                    urllib.parse.urlencode(pares), ''))


def _desembrulhar(href: str) -> str:
    """Resolve redirecionadores de buscadores (uddg, /url?q=, etc.)."""
    href = _html.unescape((href or '').strip())
    if href.startswith('//'):
        href = 'https:' + href
    if not href.lower().startswith('http'):
        return ''
    try:
        partes = urllib.parse.urlsplit(href)
    except ValueError:
        return href
    consulta = urllib.parse.parse_qs(partes.query)
    for chave in ('uddg', 'u', 'url', 'q', 'target', 'dest'):
        valores = consulta.get(chave) or []
        if valores and str(valores[0]).lower().startswith('http'):
            return str(valores[0])
    return href


def _dominio(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).netloc.lower()
    except ValueError:
        return ''


def _link_util(url: str, texto: str) -> bool:
    if not url.lower().startswith('http'):
        return False
    host = _dominio(url)
    if not host or any(marca in host for marca in _DOMINIOS_MOTOR):
        return False
    if len(texto.strip()) < 12:
        return False
    if any(ext in url.lower() for ext in ('.pdf', '.zip', '.exe', '.dmg', '.iso')):
        return False
    return True


# ---------------------------------------------------------------------------
# Motores de busca
# ---------------------------------------------------------------------------

def _requisitar(url: str, dados=None, timeout: int = 12, max_bytes: int = 1_200_000):
    requisicao = urllib.request.Request(url, data=dados, headers=_CABECALHOS)
    with urllib.request.urlopen(requisicao, timeout=timeout) as resposta:
        status = getattr(resposta, 'status', 200) or 200
        tipo = resposta.headers.get('Content-Type', '') or ''
        bruto = resposta.read(max_bytes)
    if bruto[:4] == b'%PDF':
        return '', status
    charset = 'utf-8'
    achado = _RE_CHARSET.search(tipo)
    if achado:
        charset = achado.group(1)
    try:
        return bruto.decode(charset, errors='replace'), status
    except LookupError:
        return bruto.decode('utf-8', errors='replace'), status


def _links_por_ancoras(html_texto: str, dentro_de=None) -> list:
    """Pares (título, url) a partir de âncoras, opcionalmente só dentro de uma tag."""
    alvo = html_texto or ''
    if dentro_de:
        blocos = re.findall(r'(?is)<' + dentro_de + r'\b[^>]*>([\s\S]*?)</' + dentro_de + r'\s*>', alvo)
        alvo = ' '.join(blocos) or alvo
    saida, vistos = [], set()
    for m in _RE_ANCORA.finditer(alvo):
        url = _desembrulhar(m.group(1))
        texto = _colapsar(_decodificar(re.sub(r'<[^>]+>', ' ', m.group(2))))
        if not _link_util(url, texto):
            continue
        canon = url_canonica(url)
        if canon in vistos:
            continue
        vistos.add(canon)
        saida.append({'titulo': texto[:240], 'url': url})
    return saida


def _motor_ddg(consulta: str, timeout: int, lite: bool = False) -> list:
    base = 'https://lite.duckduckgo.com/lite/' if lite else 'https://html.duckduckgo.com/html/'
    dados = urllib.parse.urlencode({'q': consulta, 'kl': 'br-pt'}).encode('utf-8')
    html_texto, _ = _requisitar(base, dados, timeout)
    if lite:
        return _links_por_ancoras(html_texto)
    return _links_por_ancoras(html_texto, dentro_de='table') or _links_por_ancoras(html_texto)


def _motor_bing(consulta: str, timeout: int) -> list:
    url = 'https://www.bing.com/search?' + urllib.parse.urlencode(
        {'q': consulta, 'setlang': 'pt-br', 'cc': 'BR'})
    html_texto, _ = _requisitar(url, None, timeout)
    saida = _links_por_ancoras(html_texto, dentro_de='li')
    if not saida:
        saida = _links_por_ancoras(html_texto)
    return saida


def _motor_mojeek(consulta: str, timeout: int) -> list:
    url = 'https://www.mojeek.com/search?' + urllib.parse.urlencode({'q': consulta})
    html_texto, _ = _requisitar(url, None, timeout)
    return _links_por_ancoras(html_texto, dentro_de='ul')


def _motor_brave(consulta: str, timeout: int) -> list:
    url = 'https://search.brave.com/search?' + urllib.parse.urlencode({'q': consulta, 'source': 'web'})
    html_texto, _ = _requisitar(url, None, timeout)
    return _links_por_ancoras(html_texto)


def _motor_searx(consulta: str, timeout: int) -> list:
    for base in _SEARX_INSTANCIAS:
        try:
            url = base + '/search?' + urllib.parse.urlencode({'q': consulta, 'format': 'json'})
            html_texto, status = _requisitar(url, None, min(timeout, 8))
        except Exception:  # noqa: BLE001 - instância pública pode cair
            continue
        if status >= 400 or not html_texto.strip().startswith(('{', '[')):
            continue
        try:
            import json
            dados = json.loads(html_texto)
        except ValueError:
            continue
        resultados = []
        for item in (dados.get('results') or [])[:20]:
            url_item = str(item.get('url') or '')
            titulo = _colapsar(str(item.get('title') or ''))
            if _link_util(url_item, titulo):
                resultados.append({'titulo': titulo[:240], 'url': url_item})
        if resultados:
            return resultados
    return []


def _motor_wikipedia(consulta: str, timeout: int) -> list:
    """Busca enciclopédica: título + resumo curto via API pública."""
    idioma = 'pt'
    url = ('https://{}.wikipedia.org/w/api.php?'.format(idioma)
           + urllib.parse.urlencode({
               'action': 'query', 'list': 'search', 'srsearch': consulta,
               'format': 'json', 'srlimit': 3,
           }))
    try:
        html_texto, _ = _requisitar(url, None, min(timeout, 8))
        import json
        dados = json.loads(html_texto)
    except Exception:  # noqa: BLE001
        return []
    saida = []
    for item in ((dados.get('query') or {}).get('search') or [])[:3]:
        titulo = _colapsar(_decodificar(str(item.get('title') or '')))
        if titulo:
            saida.append({
                'titulo': titulo[:240],
                'url': 'https://{}.wikipedia.org/wiki/{}'.format(
                    idioma, urllib.parse.quote(titulo.replace(' ', '_'))),
            })
    return saida


_EXECUTORES = {
    'ddg_html': lambda c, t: _motor_ddg(c, t, lite=False),
    'ddg_lite': lambda c, t: _motor_ddg(c, t, lite=True),
    'bing': _motor_bing,
    'mojeek': _motor_mojeek,
    'brave': _motor_brave,
    'searx': _motor_searx,
    'wikipedia': _motor_wikipedia,
}


def _motivo(texto: str, status) -> str:
    baixo = (texto or '').lower()
    if status in (403, 429) or 'captcha' in baixo or 'unusual traffic' in baixo:
        return 'bloqueado'
    if status and status >= 400:
        return 'erro_http'
    if not (texto or '').strip():
        return 'vazio'
    return 'sem_resultados'


def coletar_links(consulta: str, motores=None, timeout: int = 12) -> dict:
    """Consulta os motores em cascata e devolve links + diagnóstico de cada um."""
    consulta = (consulta or '').strip()
    ordem = list(motores) if motores else list(_MOTORES)
    engines, links, motor_usado = [], [], None
    for nome in ordem:
        executor = _EXECUTORES.get(nome)
        if not executor:
            engines.append({'motor': nome, 'status': 'desconhecido', 'links': 0, 'http': None})
            continue
        iniciou = time.time()
        try:
            achados = executor(consulta, timeout)
            erro = None
        except Exception as exc:  # noqa: BLE001 - motor indisponível é normal
            achados, erro = [], '{}: {}'.format(type(exc).__name__, str(exc)[:160])
        duracao = round(time.time() - iniciou, 2)
        if erro:
            engines.append({'motor': nome, 'status': 'erro', 'links': 0,
                            'http': None, 'detalhe': erro, 'segundos': duracao})
            continue
        engines.append({
            'motor': nome,
            'status': 'ok' if achados else 'sem_resultados',
            'links': len(achados), 'http': 200, 'segundos': duracao,
        })
        if achados:
            links = achados
            motor_usado = nome
            # Wikipédia é complemento: se veio de outro motor, mantém a cascata.
            break

    vistos, unicos = set(), []
    for link in links:
        canon = url_canonica(link['url'])
        if canon in vistos:
            continue
        vistos.add(canon)
        unicos.append({**link, 'canonica': canon})

    # Poucos resultados? A Wikipédia entra como complemento, não substituta.
    if len(unicos) < 4 and 'wikipedia' not in ordem:
        try:
            extras = _motor_wikipedia(consulta, timeout)
        except Exception:  # noqa: BLE001
            extras = []
        for link in extras:
            canon = url_canonica(link['url'])
            if canon in vistos:
                continue
            vistos.add(canon)
            unicos.append({**link, 'canonica': canon})
        engines.append({'motor': 'wikipedia', 'status': 'ok' if extras else 'sem_resultados',
                        'links': len(extras), 'http': 200, 'complemento': True})
        if extras and not motor_usado:
            motor_usado = 'wikipedia'

    return {'consulta': consulta, 'links': unicos, 'engines': engines, 'motor_usado': motor_usado}


# ---------------------------------------------------------------------------
# Relevância
# ---------------------------------------------------------------------------

def _termos(consulta: str) -> list:
    return [t for t in _RE_TERMO.findall((consulta or '').lower()) if t not in _PARADAS]


def relevancia(consulta: str, titulo: str, conteudo: str) -> int:
    """Aderência textual heurística da fonte à consulta, de 0 a 100."""
    termos = _termos(consulta)
    if not termos:
        return 0
    titulo = titulo or ''
    base = (titulo + ' ' + (conteudo or '')).lower()
    if not base.strip():
        return 0
    achados = sum(1 for t in termos if t in base)
    cobertura = achados / float(len(termos))
    ocorrencias = sum(base.count(t) for t in termos)
    densidade = min(1.0, (ocorrencias / max(1.0, len(base) / 1000.0)) / 8.0)
    bonus = 0.15 if any(t in titulo.lower() for t in termos) else 0.0
    # Fonte enciclopédica é um bom sinal para perguntas factuais.
    if 'wikipedia.org' in base[:3000]:
        bonus += 0.05
    return int(round(min(100.0, (0.75 * cobertura + 0.25 * densidade + bonus) * 100)))


def ranking_fontes(consulta: str, itens: list, limite_dominio: int = 2) -> list:
    """Ordena por relevância e limita repetições do mesmo domínio."""
    ordenado = sorted(itens, key=lambda r: r.get('relevancia', 0), reverse=True)
    contagem, saida = {}, []
    for item in ordenado:
        dominio = item.get('dominio') or _dominio(item.get('url', ''))
        if contagem.get(dominio, 0) >= limite_dominio:
            continue
        contagem[dominio] = contagem.get(dominio, 0) + 1
        saida.append(item)
    return saida


# ---------------------------------------------------------------------------
# Serviço completo (usa o navegador se `navegador` for passado)
# ---------------------------------------------------------------------------

_SINAIS_JS = (
    'enable javascript', 'enable js', 'javascript is required', 'javascript is disabled',
    'javascript must be enabled', 'requires javascript', 'turn on javascript',
    'ative o javascript', 'habilite o javascript', 'javascript desativado',
    'precisa de javascript', 'necessário javascript', 'necessario javascript',
)


def precisa_renderizar(html_texto: str, texto_extraido: str) -> bool:
    """O navegador só entra quando a página realmente depende de JavaScript.

    Sem isso, qualquer página curta (uma ficha, um aviso) abria o Chromium sem
    necessidade — e a mini tela aparecia em respostas onde ele não fez falta.
    """
    texto = (texto_extraido or '').strip()
    if len(texto) >= 600:
        return False
    html_baixo = (html_texto or '').lower()
    if not html_baixo:
        return False
    if any(sinal in html_baixo for sinal in _SINAIS_JS):
        return True
    if len(texto) >= 220:
        return False
    # Sobrou quase nada de texto: só vale se houver script de verdade.
    return '<script' in html_baixo


def _baixar_pagina(url: str, timeout: int) -> str:
    """Baixa a página e devolve o HTML bruto."""
    html_texto, status = _requisitar(url, None, timeout)
    if status and status >= 400:
        raise RuntimeError('HTTP {}'.format(status))
    return html_texto


def pesquisar(consulta, max_fontes=5, max_chars_por_fonte=4500, max_chars_total=18000,
              timeout=12, motores=None, usar_cache=True, renderizar=None,
              pagina_inicial=None):
    """Busca na web, baixa as páginas em paralelo e devolve fontes ranqueadas.

    `renderizar` é uma função opcional `(url) -> html` (normalmente o Chromium
    próprio). Ela só é usada quando a página volta vazia ou pequena demais.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    consulta = (consulta or '').strip()
    vazio = {
        'consulta': consulta, 'resultados': [], 'falhas': [], 'total_fontes': 0,
        'chars_totais': 0, 'truncado': False, 'confianca': 'baixa',
        'lacunas': ['consulta vazia'],
        'diagnostico': {'engines': [], 'motor_usado': None, 'urls_tentadas': 0,
                        'urls_falhas': 0, 'renderizadas': 0, 'cache_hit': False},
        'status': 'erro', 'erro': 'consulta vazia',
    }
    if not consulta:
        return vazio

    descoberta = coletar_links(consulta, motores=motores, timeout=timeout)
    engines = descoberta['engines']
    motor_usado = descoberta['motor_usado']

    # Se nenhum motor HTTP entregou nada e há navegador, tenta renderizar.
    renderizadas = 0
    if not descoberta['links'] and pagina_inicial:
        try:
            html_busca = pagina_inicial(descoberta)
            if html_busca:
                links = _links_por_ancoras(html_busca)
                if links:
                    descoberta['links'] = links
                    motor_usado = 'navegador'
                    engines.append({'motor': 'navegador', 'status': 'ok',
                                    'links': len(links), 'http': 200})
        except Exception as exc:  # noqa: BLE001
            engines.append({'motor': 'navegador', 'status': 'erro', 'links': 0,
                            'http': None, 'detalhe': str(exc)[:160]})

    fila = descoberta['links'][:max(8, int(max_fontes) * 3)]

    baixados, falhas = [], []

    def baixar(item):
        html_pagina = _baixar_pagina(item['url'], timeout)
        artigo = extrair_artigo(html_pagina)
        if renderizar and precisa_renderizar(html_pagina, artigo.get('texto')):
            try:
                html_render = renderizar(item['url'])
                if html_render:
                    artigo2 = extrair_artigo(html_render)
                    if artigo2['chars'] > artigo['chars']:
                        artigo = artigo2
                        artigo['renderizado'] = True
            except Exception:  # noqa: BLE001 - usa o que já tem
                pass
        return artigo

    if fila:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futuros = {pool.submit(baixar, item): item for item in fila}
            for futuro in as_completed(futuros):
                item = futuros[futuro]
                try:
                    artigo = futuro.result()
                except Exception as exc:  # noqa: BLE001
                    falhas.append({'url': item['url'], 'erro': str(exc)[:160]})
                    continue
                texto = artigo.get('texto') or ''
                if len(texto) < 220:
                    falhas.append({'url': item['url'], 'erro': 'conteúdo insuficiente'})
                    continue
                if artigo.get('renderizado'):
                    renderizadas += 1
                titulo = artigo.get('titulo') or item['titulo']
                baixados.append({
                    'titulo': titulo or item['url'],
                    'url': item['url'],
                    'dominio': _dominio(item['url']),
                    'conteudo': texto,
                    'markdown': _para_markdown_seguro(artigo, item),
                    'chars': len(texto),
                    'relevancia': relevancia(consulta, titulo, texto),
                    'renderizado': bool(artigo.get('renderizado')),
                    'erro': None,
                })

    rankeados = ranking_fontes(consulta, baixados)
    selecionados, chars_totais, truncado = [], 0, False
    fontes_truncadas = 0
    for item in rankeados:
        if len(selecionados) >= int(max_fontes):
            break
        espaco = int(max_chars_total) - chars_totais
        if espaco <= 250:
            truncado = True
            break
        limite = min(int(max_chars_por_fonte), espaco)
        texto = item['conteudo']
        cortado = len(texto) > limite
        if cortado:
            texto = texto[:limite]
            fontes_truncadas += 1
        item = dict(item)
        item['conteudo'] = texto
        item['markdown'] = (item.get('markdown') or texto)[:limite]
        item['chars'] = len(texto)
        item['truncado'] = cortado
        chars_totais += len(texto)
        selecionados.append(item)

    ok = [r for r in selecionados if not r['erro']]
    if not ok or truncado or len(ok) < 2:
        confianca = 'baixa'
    elif len(ok) >= 3:
        confianca = 'alta'
    else:
        confianca = 'media'

    lacunas = []
    if not ok:
        lacunas.append('nenhuma página textual recuperada')
    if len(ok) == 1:
        lacunas.append('apenas uma fonte utilizável')
    if truncado:
        lacunas.append('orçamento total de caracteres esgotado')
    elif fontes_truncadas:
        lacunas.append('{} fonte(s) cortada(s) no limite por fonte'.format(fontes_truncadas))
    if not motor_usado:
        lacunas.append('nenhum motor retornou links: ver diagnostico.engines')

    if ok:
        status = 'ok'
    elif any(e.get('status') == 'bloqueado' for e in engines):
        status = 'bloqueado'
    elif any(e.get('status') == 'erro' for e in engines):
        status = 'erro'
    else:
        status = 'vazio'

    return {
        'consulta': consulta,
        'resultados': selecionados,
        'falhas': falhas,
        'total_fontes': len(ok),
        'chars_totais': chars_totais,
        'truncado': truncado,
        'fontes_truncadas': fontes_truncadas,
        'confianca': confianca,
        'lacunas': lacunas,
        'diagnostico': {
            'engines': engines,
            'motor_usado': motor_usado,
            'urls_tentadas': len(fila),
            'urls_falhas': len(falhas),
            'renderizadas': renderizadas,
            'cache_hit': False,
        },
        'status': status,
        'erro': None,
    }


def _para_markdown_seguro(artigo: dict, item: dict) -> str:
    texto = artigo.get('texto') or ''
    titulo = artigo.get('titulo') or item.get('titulo') or ''
    partes = []
    if titulo:
        partes.append('# ' + titulo.strip())
    partes.append('Fonte: ' + item.get('url', ''))
    if artigo.get('descricao'):
        partes.append('> ' + str(artigo['descricao']).strip())
    if texto:
        partes.append(texto)
    return '\n\n'.join(partes).strip()


def apenas_links(consulta: str, motores=None, timeout: int = 12) -> dict:
    """Atalho: só descobre links, sem baixar páginas."""
    descoberta = coletar_links(consulta, motores=motores, timeout=timeout)
    return {
        'consulta': consulta,
        'links': [{'titulo': l['titulo'], 'url': l['url']} for l in descoberta['links']],
        'engines': descoberta['engines'],
        'motor_usado': descoberta['motor_usado'],
    }


def pesquisar_varias(consultas, max_fontes=3, **kwargs) -> dict:
    """Executa várias consultas e consolida as fontes sem repetir URL."""
    resultados, vistos = [], set()
    for consulta in consultas or []:
        parcial = pesquisar(consulta, max_fontes=max_fontes, **kwargs)
        for item in parcial.get('resultados') or []:
            canon = url_canonica(item.get('url') or '')
            if canon in vistos:
                continue
            vistos.add(canon)
            item = dict(item)
            item['consulta'] = consulta
            resultados.append(item)
    return {'consultas': list(consultas or []), 'resultados': resultados,
            'total_fontes': len(resultados)}


def testar() -> dict:
    """Autoteste offline da extração (não depende de rede)."""
    html_exemplo = """
    <html><head><title>Teste de extração</title>
    <meta name="description" content="Uma descrição suficientemente longa para ser capturada pelo extrator de metadados.">
    </head><body>
    <nav>menu | inicio | contato | sobre</nav>
    <article>
      <h1>Titulo do artigo</h1>
      <p>Primeiro paragrafo com conteudo real e suficiente para passar do limite minimo.</p>
      <ul><li>item um</li><li>item dois</li></ul>
      <p>Segundo paragrafo, tambem com texto util sobre o assunto pesquisado.</p>
    </article>
    <footer>rodape | politica | termos</footer>
    </body></html>
    """
    artigo = extrair_artigo(html_exemplo)
    markdown = html_para_markdown(html_exemplo)
    nenhum_menu = 'menu | inicio' not in artigo['texto']
    sem_doctype = '<!DOCTYPE' not in artigo['texto'] and '<!DOCTYPE' not in markdown
    return {
        'ok': (artigo['chars'] > 0 and 'Primeiro paragrafo' in artigo['texto']
               and nenhum_menu and ('# ' in markdown) and sem_doctype
               and precisa_renderizar('<html><script>x</script></html>', '')
               and not precisa_renderizar('<html><p>' + 'texto ' * 200 + '</p></html>', 'texto ' * 200)),
        'chars': artigo['chars'],
        'sem_menu': nenhum_menu,
        'sem_doctype': sem_doctype,
        'markdown_tem_titulo': '# ' in markdown,
        'canonica': url_canonica('https://WWW.Exemplo.com/a/?utm_source=x&b=2#top') == 'https://exemplo.com/a?b=2',
    }


if __name__ == '__main__':
    import json
    print(json.dumps(testar(), ensure_ascii=False, indent=2))
