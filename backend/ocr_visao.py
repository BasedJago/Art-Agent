# -*- coding: utf-8 -*-
"""OCR e localização de alvos em imagens (Tesseract CLI + Pillow).

Para que serve: o Chromium do Art devolve uma imagem da página, mas a imagem
não diz onde está o botão "Aceitar cookies". Este módulo lê o texto da imagem,
descobre a posição (em pixels da imagem original) de cada palavra e permite
clicar no lugar certo com o mouse.

Regras de ouro:

* **nunca levantar exceção** para o chamador — qualquer falha vira
  ``{'ok': False, ..., 'erro': '...'}``;
* coordenadas sempre em **pixels da imagem original** (a conversão para CSS é
  responsabilidade de quem clica);
* o Tesseract é localizado no PATH, nos caminhos usuais do instalador do
  Windows e na variável de ambiente ``TESSERACT_CMD``.

O Tesseract é chamado **diretamente** (``tesseract.exe`` com saída TSV), sem
pytesseract/pandas: isso mantém o executável empacotado leve e evita arrastar
bibliotecas de ciência de dados para dentro do Art.

Dependências: Pillow (para abrir/redimensionar a imagem). O binário do Tesseract
(``tesseract.exe``) é externo; se não existir, `disponivel()` explica o motivo
e as funções devolvem ``ok: False`` sem quebrar o aplicativo.
"""

from __future__ import annotations

import difflib
import io
import os
import re
import shutil
import subprocess
import threading
import unicodedata

# ---------------------------------------------------------------------------
# Estado do Tesseract (resolvido uma única vez, de forma preguiçosa)
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_estado = {
    'resolvido': False,
    'cmd': None,
    'idiomas': [],
    'erro': '',
    'pytesseract': None,
}

_RE_CMD = re.compile(r'^[A-Za-z]:\\.*tesseract\.exe$', re.I)


def _candidatos_cmd() -> list:
    candidatos = [
        os.environ.get('TESSERACT_CMD') or '',
        shutil.which('tesseract') or '',
        r'C:\Program Files\Tesseract-OCR\tesseract.exe',
        r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
        os.path.expandvars(r'%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe'),
        os.path.expandvars(r'%PROGRAMFILES%\Tesseract-OCR\tesseract.exe'),
    ]
    saida, vistos = [], set()
    for item in candidatos:
        if not item:
            continue
        item = str(item).strip().strip('"')
        if not item or item in vistos:
            continue
        vistos.add(item)
        if os.path.isfile(item):
            saida.append(item)
    return saida


def _resolver(forcar: bool = False) -> dict:
    """Localiza o executável do Tesseract (CLI) e os idiomas instalados.

    Usamos o `tesseract.exe` diretamente (saída TSV), sem pytesseract/pandas:
    assim o OCR continua funcionando no executável empacotado e não arrasta
    bibliotecas pesadas para o programa.
    """
    with _lock:
        if _estado['resolvido'] and not forcar:
            return dict(_estado)
        _estado.update({'resolvido': True, 'cmd': None, 'idiomas': [],
                        'erro': '', 'pytesseract': None})
        candidatos = _candidatos_cmd()
        if not candidatos:
            _estado['erro'] = (
                'Tesseract-OCR não encontrado (instale em Program Files ou '
                'defina TESSERACT_CMD).'
            )
            return dict(_estado)
        cmd = candidatos[0]
        _estado['cmd'] = cmd
        idiomas = _listar_idiomas(cmd)
        _estado['idiomas'] = idiomas
        if not idiomas:
            _estado['erro'] = (
                'O Tesseract respondeu sem idiomas instalados. Reinstale com o '
                'idioma "por" (português) ou use o idioma "eng".'
            )
        return dict(_estado)


def _listar_idiomas(cmd: str) -> list:
    """Executa ``tesseract --list-langs`` e devolve os códigos instalados."""
    try:
        proc = subprocess.run(
            [cmd, '--list-langs'], capture_output=True, text=True,
            timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except Exception:  # noqa: BLE001 - alguns binários antigos não suportam
        return []
    linhas = (proc.stdout or '').splitlines()
    idiomas = []
    for linha in linhas:
        texto = linha.strip()
        if not texto or texto.lower().startswith(('list of', 'lista de')):
            continue
        if re.match(r'^[a-z]{2,3}(_[A-Za-z]+)?$', texto):
            idiomas.append(texto)
    return idiomas



def disponivel() -> dict:
    """Estado do OCR: ``{'ok', 'tesseract', 'idiomas', 'erro'}``."""
    estado = _resolver()
    return {
        'ok': bool(estado.get('cmd') and not estado.get('erro')),
        'tesseract': estado.get('cmd'),
        'idiomas': list(estado.get('idiomas') or []),
        'erro': estado.get('erro') or '',
    }


# ---------------------------------------------------------------------------
# Imagem: bytes PNG/JPEG | caminho | PIL.Image
# ---------------------------------------------------------------------------

def _carregar(imagem):
    """Devolve (PIL.Image, erro). Nunca levanta."""
    try:
        from PIL import Image
    except Exception as exc:  # noqa: BLE001
        return None, 'Pillow indisponível: {}'.format(exc)
    try:
        if imagem is None:
            return None, 'imagem vazia'
        if isinstance(imagem, Image.Image):
            img = imagem
        elif isinstance(imagem, (bytes, bytearray, memoryview)):
            if not imagem:
                return None, 'bytes de imagem vazios'
            img = Image.open(io.BytesIO(bytes(imagem)))
        elif isinstance(imagem, (str, os.PathLike)):
            caminho = os.fspath(imagem)
            if not os.path.isfile(caminho):
                return None, 'arquivo de imagem não existe: {}'.format(caminho)
            img = Image.open(caminho)
        else:
            return None, 'formato de imagem não suportado: {}'.format(type(imagem).__name__)
        if getattr(img, 'mode', '') not in ('RGB', 'L'):
            img = img.convert('RGB')
        elif getattr(img, 'mode', '') == 'L':
            img = img.convert('RGB')
        img.load()
        return img, ''
    except Exception as exc:  # noqa: BLE001
        return None, 'não foi possível abrir a imagem: {}'.format(exc)


def _idioma_efetivo(idioma: str) -> str:
    """Escolhe um idioma realmente instalado (ex.: ``por+eng`` -> ``eng``)."""
    estado = _resolver()
    idiomas = list(estado.get('idiomas') or [])
    pedido = (idioma or 'por+eng').strip() or 'por+eng'
    if not idiomas:
        return pedido
    disponiveis = {item.lower() for item in idiomas}
    pedacos = [p for p in pedido.split('+') if p]
    validos = [p for p in pedacos if p.lower() in disponiveis]
    if validos:
        return '+'.join(validos)
    for padrao in ('por', 'eng'):
        if padrao in disponiveis:
            return padrao
    return idiomas[0]


# ---------------------------------------------------------------------------
# Normalização de texto (sem acento, sem caixa, sem pontuação)
# ---------------------------------------------------------------------------

def _sem_acento(texto: str) -> str:
    normalizado = unicodedata.normalize('NFKD', str(texto or ''))
    return ''.join(c for c in normalizado if not unicodedata.combining(c))


def normalizar(texto) -> str:
    """Texto comparável: minúsculo, sem acento, só letras/números e espaços."""
    base = _sem_acento(str(texto or '')).lower()
    base = re.sub(r'[^a-z0-9]+', ' ', base)
    return ' '.join(base.split())


def _para_float(valor, padrao=0.0) -> float:
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return padrao
    return numero


# ---------------------------------------------------------------------------
# OCR -> palavras e linhas
# ---------------------------------------------------------------------------

def _extrair_palavras(img, idioma: str = 'por+eng') -> dict:
    """Roda o Tesseract (CLI, saída TSV) e devolve palavras + linhas."""
    estado = _resolver()
    cmd = estado.get('cmd')
    if not cmd:
        raise RuntimeError(estado.get('erro') or 'Tesseract indisponível.')
    largura, altura = img.size
    caminho = None
    try:
        import tempfile
        descritor, caminho = tempfile.mkstemp(prefix='art_ocr_', suffix='.png')
        os.close(descritor)
        img.save(caminho, format='PNG')
        proc = subprocess.run(
            [cmd, caminho, 'stdout', '-l', _idioma_efetivo(idioma), 'tsv'],
            capture_output=True, text=True, timeout=90,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if proc.returncode != 0:
            erro = (proc.stderr or proc.stdout or '').strip()[:300]
            raise RuntimeError('tesseract falhou ({}): {}'.format(proc.returncode, erro))
        linhas_tsv = (proc.stdout or '').splitlines()
    finally:
        if caminho:
            try:
                os.unlink(caminho)
            except OSError:
                pass

    palavras = []
    linhas = {}
    ordem = []
    for indice, linha in enumerate(linhas_tsv):
        colunas = linha.split('\t')
        if indice == 0 or len(colunas) < 12:
            continue
        texto = str(colunas[11] or '').strip()
        if not texto:
            continue
        try:
            conf = float(colunas[10])
            x = int(colunas[6])
            y = int(colunas[7])
            w = int(colunas[8])
            h = int(colunas[9])
        except (TypeError, ValueError):
            continue
        if conf < 0 or w <= 0 or h <= 0:
            continue
        palavras.append({'texto': texto, 'x': x, 'y': y, 'w': w, 'h': h,
                         'conf': round(conf, 2)})
        chave = (colunas[2], colunas[3], colunas[4])
        if chave not in linhas:
            linhas[chave] = []
            ordem.append(chave)
        linhas[chave].append(texto)

    return {
        'palavras': palavras,
        'texto': '\n'.join(' '.join(linhas[chave]) for chave in ordem),
        'largura': int(largura),
        'altura': int(altura),
    }


def ler_texto(imagem, idioma='por+eng') -> dict:
    """Lê a imagem e devolve texto, palavras e dimensões.

    Retorno: ``{'ok', 'texto', 'palavras': [{'texto','x','y','w','h','conf'}],
    'largura', 'altura', 'erro'}``. ``x/y`` em pixels da imagem original.
    """
    img, erro = _carregar(imagem)
    if img is None:
        return {'ok': False, 'texto': '', 'palavras': [], 'largura': 0,
                'altura': 0, 'erro': erro}
    try:
        idioma_ok = _idioma_efetivo(idioma)
        dados = _extrair_palavras(img, idioma)
        return {'ok': True, 'texto': dados['texto'], 'palavras': dados['palavras'],
                'largura': dados['largura'], 'altura': dados['altura'],
                'idioma': idioma_ok, 'erro': ''}
    except Exception as exc:  # noqa: BLE001 - OCR nunca derruba o chamador
        return {'ok': False, 'texto': '', 'palavras': [],
                'largura': int(getattr(img, 'size', (0, 0))[0] or 0),
                'altura': int(getattr(img, 'size', (0, 0))[1] or 0),
                'erro': '{}: {}'.format(type(exc).__name__, str(exc)[:300])}


# ---------------------------------------------------------------------------
# Localização de alvos
# ---------------------------------------------------------------------------

def _achar_em_palavras(palavras: list, alvo: str, tolerancia: float = 0.66) -> dict:
    """Melhor janela de palavras que casa com ``alvo``."""
    alvo_norm = normalizar(alvo)
    if not alvo_norm:
        return {'ok': False, 'erro': 'alvo vazio'}
    if not palavras:
        return {'ok': False, 'erro': 'nenhuma palavra reconhecida na imagem'}
    partes_alvo = alvo_norm.split()
    if not partes_alvo:
        return {'ok': False, 'erro': 'alvo vazio'}

    n = len(partes_alvo)
    melhor = None
    total = len(palavras)
    # Testa janelas de tamanho próximo ao do alvo (OCR pode juntar/partir palavras).
    for tamanho in sorted({max(1, n - 1), n, n + 1, n + 2}):
        if tamanho > total:
            continue
        for inicio in range(0, total - tamanho + 1):
            janela = palavras[inicio:inicio + tamanho]
            candidato = normalizar(' '.join(p['texto'] for p in janela))
            if not candidato:
                continue
            ratio = difflib.SequenceMatcher(None, alvo_norm, candidato).ratio()
            if alvo_norm in candidato or candidato in alvo_norm:
                ratio = max(ratio, 0.92)
            if ratio > (melhor or {}).get('score', -1.0):
                melhor = {
                    'score': ratio,
                    'inicio': inicio,
                    'tamanho': tamanho,
                    'candidato': candidato,
                    'palavras': janela,
                }
    if not melhor:
        return {'ok': False, 'erro': 'alvo não encontrado na imagem'}
    if melhor['score'] < float(tolerancia):
        return {
            'ok': False,
            'alvo': alvo,
            'erro': 'alvo não encontrado (melhor similaridade {:.2f} < {:.2f})'.format(
                melhor['score'], float(tolerancia)),
            'confianca': round(melhor['score'], 4),
            'texto_encontrado': ' '.join(p['texto'] for p in melhor['palavras']),
        }

    janela = melhor['palavras']
    x = min(p['x'] for p in janela)
    y = min(p['y'] for p in janela)
    x2 = max(p['x'] + p['w'] for p in janela)
    y2 = max(p['y'] + p['h'] for p in janela)
    confs = [_para_float(p.get('conf'), 0.0) for p in janela]
    return {
        'ok': True,
        'alvo': alvo,
        'x': int(x),
        'y': int(y),
        'w': int(x2 - x),
        'h': int(y2 - y),
        'centro': [int(x + (x2 - x) / 2), int(y + (y2 - y) / 2)],
        'confianca': round(float(melhor['score']), 4),
        'texto_encontrado': ' '.join(p['texto'] for p in janela),
        'conf_ocr': round(sum(confs) / len(confs), 2) if confs else 0.0,
        'palavras': [dict(p) for p in janela],
        'erro': '',
    }


def encontrar_texto(imagem, alvo: str, tolerancia: float = 0.66,
                    idioma: str = 'por+eng') -> dict:
    """Acha a melhor ocorrência de ``alvo`` (1+ palavras) e devolve a caixa.

    Retorno: ``{'ok','alvo','x','y','w','h','centro','confianca',
    'texto_encontrado','palavras','erro'}`` — coordenadas em pixels da imagem.
    """
    if not str(alvo or '').strip():
        return {'ok': False, 'alvo': str(alvo or ''), 'erro': 'alvo vazio'}
    lido = ler_texto(imagem, idioma=idioma)
    if not lido.get('ok'):
        resultado = _achar_em_palavras([], alvo, tolerancia)
        resultado['erro'] = lido.get('erro') or resultado.get('erro') or 'OCR falhou'
        resultado.setdefault('alvo', alvo)
        resultado['largura'] = lido.get('largura', 0)
        resultado['altura'] = lido.get('altura', 0)
        return resultado
    resultado = _achar_em_palavras(lido['palavras'], alvo, tolerancia)
    resultado['largura'] = lido.get('largura', 0)
    resultado['altura'] = lido.get('altura', 0)
    return resultado


def encontrar_varios(imagem, alvos: list, tolerancia: float = 0.66,
                     idioma: str = 'por+eng') -> list:
    """Localiza vários alvos com uma única passada de OCR (mais rápido)."""
    alvos = [str(a or '') for a in (alvos or []) if str(a or '').strip()]
    if not alvos:
        return []
    lido = ler_texto(imagem, idioma=idioma)
    if not lido.get('ok'):
        return [{'ok': False, 'alvo': alvo, 'erro': lido.get('erro') or 'OCR falhou'}
                for alvo in alvos]
    return [_achar_em_palavras(lido['palavras'], alvo, tolerancia) for alvo in alvos]


def descrever_botoes(imagem, idioma: str = 'por+eng') -> list:
    """Palavras prováveis de botões (confiança >= 55 e altura >= 12 px)."""
    lido = ler_texto(imagem, idioma=idioma)
    if not lido.get('ok'):
        return []
    botões_achados = []
    for palavra in lido.get('palavras') or []:
        if palavra['conf'] < 55 or palavra['h'] < 12:
            continue
        botões_achados.append({
            'texto': palavra['texto'],
            'x': palavra['x'],
            'y': palavra['y'],
            'w': palavra['w'],
            'h': palavra['h'],
            'conf': palavra['conf'],
            'centro': [int(palavra['x'] + palavra['w'] / 2),
                       int(palavra['y'] + palavra['h'] / 2)],
        })
    return botões_achados


# ---------------------------------------------------------------------------
# Autoteste
# ---------------------------------------------------------------------------

def testar() -> dict:
    """Autoteste: gera uma imagem, lê, localiza alvos e descreve botões."""
    resultado = {'ok': False, 'disponivel': disponivel()}
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:  # noqa: BLE001
        resultado['erro'] = 'Pillow indisponível: {}'.format(exc)
        return resultado
    try:
        img = Image.new('RGB', (640, 200), 'white')
        desenho = ImageDraw.Draw(img)
        # Fonte padrão do Pillow é pequena; aumenta a imagem para o OCR ler bem.
        desenho.text((40, 40), 'ACEITAR TODOS OS COOKIES', fill='black')
        desenho.text((40, 110), 'Continuar para o site', fill='black')
        img = img.resize((1280, 400))
        leitura = ler_texto(img)
        achado = encontrar_texto(img, 'Aceitar todos')
        varios = encontrar_varios(img, ['Continuar', 'inexistente xyz'])
        botoes = descrever_botoes(img)
        achado_extras = encontrar_texto(img, 'Continuar', tolerancia=0.55)
        resultado.update({
            'ok': bool(leitura.get('ok') and achado.get('ok')
                       and achado.get('confianca', 0) >= 0.66
                       and achado_extras.get('ok') and len(botoes) >= 2),
            'texto': (leitura.get('texto') or '')[:200],
            'palavras': len(leitura.get('palavras') or []),
            'alvo_ok': bool(achado.get('ok')),
            'alvo_centro': achado.get('centro'),
            'alvo_confianca': achado.get('confianca'),
            'varios_ok': bool(varios and varios[0].get('ok')),
            'botoes': len(botoes),
        })
    except Exception as exc:  # noqa: BLE001
        resultado['erro'] = '{}: {}'.format(type(exc).__name__, str(exc)[:300])
    return resultado


if __name__ == '__main__':
    import json
    print(json.dumps(testar(), ensure_ascii=False, indent=2))
