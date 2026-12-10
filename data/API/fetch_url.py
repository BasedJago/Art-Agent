# Leitor de paginas web: baixa URLs e extrai texto limpo ou manchetes (titulo + link).

import html as _html
import re
import urllib.error
import urllib.parse
import urllib.request

API_PROMPT = {
    'rascunho': 'Baixa uma URL e devolve texto limpo ou manchetes (titulo + link), descartando menus e navegacao.',
    'como_ativar': 'Quando o usuario fornecer uma URL: chame buscar_texto para o texto corrido ou extrair_manchetes para titulos com links.',
    'formato_resposta': 'buscar_texto -> dict(url, titulo, content, chars_total, truncado, status, error). extrair_manchetes -> dict(url, titulo_pagina, manchetes, total, status, error).',
    'como_interpretar': 'Se error != None, reporte a falha sem inventar conteudo. Se manchetes vier vazio, a pagina depende de JavaScript. Cite a URL como fonte e nao trate o texto como verificado.',
}

_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
_HEADERS = {
    'User-Agent': _UA,
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'pt-BR,pt;q=0.9,en;q=0.8',
}
_ASPAS = (chr(34), chr(39))
_TAGS_RUIDO = 'script|style|noscript|svg|template|iframe|nav|header|footer|aside|form|menu|select'
_TAGS_BLOCO = 'p|div|li|h[1-6]|tr|article|section'
_RE_COMENTARIO = re.compile(r'(?is)<!--.*?-->')
_RE_RUIDO = re.compile(r'(?is)<(' + _TAGS_RUIDO + r')\b[^>]*>.*?</\1\s*>')
_RE_QUEBRA = re.compile(r'(?i)<br\s*/?>')
_RE_FECHA = re.compile(r'(?i)</(' + _TAGS_BLOCO + r')\s*>')
_RE_TAG = re.compile(r'(?s)<[^>]+>')
_RE_ESPACO = re.compile(r'[ \t\r\f\v]+')
_RE_LINHAS = re.compile(r'\n\s*\n+')
_RE_TITULO = re.compile(r'(?is)<title[^>]*>(.*?)</title>')
_RE_HEADING = re.compile(r'(?is)<(h[1-3])\b[^>]*>(.*?)</\1>')
_RE_ANCORA = re.compile(r'(?is)<a\b([^>]*)>(.*?)</a>')
_RE_HREF = re.compile(r'(?i)href\s*=\s*([^\s>]+)')
_RE_URL = re.compile(r'(?i)^https?://\S+$')


def _normalizar_espacos(texto):
    return _RE_ESPACO.sub(' ', (texto or '').replace('\n', ' ')).strip()


def _limpar_href(bruto):
    h = (bruto or '').strip()
    while h and h[0] in _ASPAS:
        h = h[1:]
    while h and h[-1] in _ASPAS:
        h = h[:-1]
    return h


def _sem_ruido(raw):
    if not raw:
        return ''
    return _RE_RUIDO.sub(' ', _RE_COMENTARIO.sub(' ', raw))


def _extrair_titulo(raw):
    if not raw:
        return ''
    m = _RE_TITULO.search(raw)
    if not m:
        return ''
    return _normalizar_espacos(_html.unescape(_RE_TAG.sub(' ', m.group(1))))


def _limpar_html(raw, remover_ruido=True):
    if not raw:
        return ''
    txt = _sem_ruido(raw) if remover_ruido else _RE_COMENTARIO.sub(' ', raw)
    txt = _RE_QUEBRA.sub('\n', txt)
    txt = _RE_FECHA.sub('\n', txt)
    txt = _RE_TAG.sub(' ', txt)
    txt = _html.unescape(txt)
    txt = _RE_ESPACO.sub(' ', txt)
    txt = _RE_LINHAS.sub('\n\n', txt)
    return txt.strip()


def _resolver_url(base, href):
    h = (href or '').strip()
    if not h or h.startswith('#'):
        return ''
    if h.lower().startswith(('javascript:', 'mailto:', 'tel:', 'data:')):
        return ''
    try:
        return urllib.parse.urljoin(base or '', h)
    except Exception:
        return ''


def _extrair_manchetes_do_html(raw, base_url, min_chars=25):
    if not raw:
        return []
    corpo = _sem_ruido(raw)
    achados = []
    for m in _RE_HEADING.finditer(corpo):
        texto = _normalizar_espacos(_limpar_html(m.group(2)))
        if len(texto) >= min_chars:
            achados.append((m.start(), texto, ''))
    for m in _RE_ANCORA.finditer(corpo):
        hm = _RE_HREF.search(m.group(1) or '')
        if not hm:
            continue
        texto = _normalizar_espacos(_limpar_html(m.group(2)))
        if len(texto) < min_chars:
            continue
        achados.append((m.start(), texto, _limpar_href(hm.group(1))))
    achados.sort(key=lambda item: item[0])
    vistos = set()
    saida = []
    for _, texto, href in achados:
        chave = texto.lower()
        if chave in vistos:
            continue
        vistos.add(chave)
        saida.append({'titulo': texto, 'url': _resolver_url(base_url, href)})
    return saida


def _baixar(url, timeout=15):
    if not _RE_URL.match(url or ''):
        return '', None, 'URL invalida: informe um endereco com http:// ou https://'
    requisicao = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(requisicao, timeout=timeout) as resposta:
            status = getattr(resposta, 'status', None)
            charset = resposta.headers.get_content_charset() or 'utf-8'
            raw = resposta.read().decode(charset, errors='replace')
        return raw, status, None
    except urllib.error.HTTPError as exc:
        return '', exc.code, 'HTTP {}: {}'.format(exc.code, exc.reason)
    except urllib.error.URLError as exc:
        return '', None, 'Falha de conexao: {}'.format(exc.reason)
    except Exception as exc:
        return '', None, '{}: {}'.format(type(exc).__name__, exc)


def buscar_texto(url, max_chars=4000, timeout=15, remover_menu=True):
    resultado = {'url': url or '', 'titulo': '', 'content': '', 'chars_total': 0, 'truncado': False, 'status': None, 'error': None}
    try:
        max_chars = int(max_chars)
    except (TypeError, ValueError):
        max_chars = 4000
    if max_chars <= 0:
        max_chars = 4000
    raw, status, erro = _baixar(url, timeout=timeout)
    resultado['status'] = status
    if erro:
        resultado['error'] = erro
        return resultado
    texto = _limpar_html(raw, remover_ruido=bool(remover_menu))
    resultado['titulo'] = _extrair_titulo(raw)
    resultado['chars_total'] = len(texto)
    resultado['truncado'] = len(texto) > max_chars
    resultado['content'] = texto[:max_chars]
    if not resultado['content']:
        resultado['error'] = 'Conteudo vazio apos extracao (a pagina provavelmente depende de JavaScript ou bloqueou o acesso)'
    return resultado


def extrair_manchetes(url, max_manchetes=25, timeout=15, min_chars=25):
    resultado = {'url': url or '', 'titulo_pagina': '', 'manchetes': [], 'total': 0, 'status': None, 'error': None}
    try:
        max_manchetes = max(1, int(max_manchetes))
    except (TypeError, ValueError):
        max_manchetes = 25
    raw, status, erro = _baixar(url, timeout=timeout)
    resultado['status'] = status
    if erro:
        resultado['error'] = erro
        return resultado
    resultado['titulo_pagina'] = _extrair_titulo(raw)
    itens = _extrair_manchetes_do_html(raw, url, min_chars=min_chars)
    resultado['total'] = len(itens)
    resultado['manchetes'] = itens[:max_manchetes]
    if not itens:
        resultado['error'] = 'Nenhuma manchete encontrada (conteudo provavelmente carregado por JavaScript)'
    return resultado
