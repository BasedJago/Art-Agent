# -*- coding: utf-8 -*-
"""Anexos de conversa: guarda arquivos em `data/anexos` e extrai o texto.

Regra: todo anexo fica em `data/anexos/<id>/` (arquivo original + `texto.txt` +
`meta.json`). A extração é feita no backend, sem depender do navegador:

* texto puro e código (txt, md, csv, json, xml, html, py, js...);
* **Word** (.docx) e PowerPoint (.pptx) — leitura do XML interno do pacote;
* **Excel** (.xlsx) — planilhas, células e fórmulas com valor em cache;
* **OpenDocument** (.odt/.ods/.odp) — `content.xml`;
* **PDF** — via `pypdf` (fica em `data/vendor`) com extrator interno de reserva;
* **imagens** (png/jpg/webp/bmp/tif...) — OCR pelo Tesseract do Art;
* RTF e HTML também são convertidos.

Nada é instalado no sistema: a extração usa a biblioteca já empacotada ou o
Tesseract externo (para imagens), com aviso claro quando algo não puder ser lido.
"""

from __future__ import annotations

import base64
import html as _html
import json
import re
import shutil
import time
import uuid
import zipfile
import zlib
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

from backend import paths

DIR = paths.data_dir() / 'anexos'
LIMITE_BYTES = 40 * 1024 * 1024
LIMITE_TEXTO_POR_ANEXO = 20000
LIMITE_TEXTO_TOTAL = 60000

_EXT_TEXTO = {
    '.txt', '.md', '.markdown', '.csv', '.tsv', '.json', '.jsonl', '.xml', '.html',
    '.htm', '.yaml', '.yml', '.ini', '.cfg', '.conf', '.log', '.py', '.js', '.ts',
    '.jsx', '.tsx', '.css', '.scss', '.sql', '.sh', '.bat', '.cmd', '.ps1', '.java',
    '.c', '.h', '.cpp', '.hpp', '.cs', '.go', '.rs', '.rb', '.php', '.swift', '.kt',
    '.r', '.m', '.tex', '.srt', '.vtt', '.toml', '.env',
}
_EXT_IMAGEM = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff', '.gif'}
_RE_ID = re.compile(r'^[a-f0-9]{8,32}$')
_RE_INVALIDO = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# ---------------------------------------------------------------------------
# Apoio
# ---------------------------------------------------------------------------

def _limpar_nome(nome: str) -> str:
    nome = (nome or 'arquivo').replace('\\', '/').split('/')[-1].strip()
    nome = _RE_INVALIDO.sub('_', nome)[:180].strip(' .') or 'arquivo'
    return nome


def _parece_texto(texto: str) -> bool:
    if not texto:
        return False
    if '\x00' in texto:
        return False
    amostra = texto[:20000]
    imprimiveis = sum(1 for c in amostra if c.isprintable() or c in '\n\r\t')
    return imprimiveis / max(1, len(amostra)) >= 0.80


def _decodificar(dados: bytes) -> tuple:
    for codificacao in ('utf-8-sig', 'utf-8', 'utf-16', 'cp1252', 'latin-1'):
        try:
            texto = dados.decode(codificacao)
        except (UnicodeDecodeError, LookupError):
            continue
        if _parece_texto(texto):
            return texto, codificacao
    return None, ''


def _limpar_texto(texto: str, limite: int = 400000) -> str:
    texto = (texto or '').replace('\x00', '')
    texto = re.sub(r'[ \t]+\n', '\n', texto)
    texto = re.sub(r'\n{3,}', '\n\n', texto)
    return texto.strip()[:limite]


# ---------------------------------------------------------------------------
# Formatos Office (XML dentro do .zip)
# ---------------------------------------------------------------------------

_NS_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
_NS_A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
_NS_S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
_NS_ODF = '{urn:oasis:names:tc:opendocument:xmlns:text:1.0}'


def _docx(caminho: Path) -> tuple:
    with zipfile.ZipFile(caminho) as pacote:
        xml = pacote.read('word/document.xml')
    raiz = ET.fromstring(xml)
    paragrafos = []
    for paragrafo in raiz.iter(_NS_W + 'p'):
        partes = [t.text or '' for t in paragrafo.iter(_NS_W + 't')]
        if partes:
            paragrafos.append(''.join(partes))
    return '\n'.join(paragrafos), 'docx'


def _xlsx(caminho: Path) -> tuple:
    with zipfile.ZipFile(caminho) as pacote:
        nomes = pacote.namelist()
        compartilhadas = []
        if 'xl/sharedStrings.xml' in nomes:
            raiz = ET.fromstring(pacote.read('xl/sharedStrings.xml'))
            for si in raiz.iter(_NS_S + 'si'):
                compartilhadas.append(''.join(t.text or '' for t in si.iter(_NS_S + 't')))
        titulos = {}
        if 'xl/workbook.xml' in nomes:
            try:
                raiz = ET.fromstring(pacote.read('xl/workbook.xml'))
                for i, folha in enumerate(raiz.iter(_NS_S + 'sheet')):
                    titulos[i + 1] = folha.attrib.get('name') or 'Planilha {}'.format(i + 1)
            except ET.ParseError:
                pass
        linhas = []
        folhas = sorted(
            (n for n in nomes if re.match(r'xl/worksheets/sheet\d+\.xml$', n)),
            key=lambda n: int(re.search(r'sheet(\d+)\.xml$', n).group(1)),
        )
        for indice, nome_folha in enumerate(folhas, start=1):
            raiz = ET.fromstring(pacote.read(nome_folha))
            linhas.append('## {}'.format(titulos.get(indice, nome_folha)))
            for linha in raiz.iter(_NS_S + 'row'):
                valores = []
                for celula in linha.iter(_NS_S + 'c'):
                    tipo = celula.attrib.get('t') or ''
                    valor = ''
                    if tipo == 'inlineStr':
                        valor = ''.join(t.text or '' for t in celula.iter(_NS_S + 't'))
                    else:
                        v = celula.find(_NS_S + 'v')
                        if v is not None and v.text is not None:
                            if tipo == 's':
                                try:
                                    valor = compartilhadas[int(v.text)]
                                except (ValueError, IndexError):
                                    valor = v.text
                            else:
                                valor = v.text
                    if valor:
                        valores.append(valor)
                if valores:
                    linhas.append('\t'.join(valores))
    return '\n'.join(linhas), 'xlsx'


def _pptx(caminho: Path) -> tuple:
    with zipfile.ZipFile(caminho) as pacote:
        slides = sorted(
            (n for n in pacote.namelist() if re.match(r'ppt/slides/slide\d+\.xml$', n)),
            key=lambda n: int(re.search(r'slide(\d+)\.xml$', n).group(1)),
        )
        partes = []
        for numero, nome in enumerate(slides, start=1):
            raiz = ET.fromstring(pacote.read(nome))
            textos = [t.text or '' for t in raiz.iter(_NS_A + 't')]
            if any(x.strip() for x in textos):
                partes.append('## Slide {}'.format(numero))
                partes.append('\n'.join(x for x in textos if x.strip()))
    return '\n'.join(partes), 'pptx'


def _odf(caminho: Path) -> tuple:
    with zipfile.ZipFile(caminho) as pacote:
        xml = pacote.read('content.xml')
    raiz = ET.fromstring(xml)
    linhas = []
    for paragrafo in raiz.iter(_NS_ODF + 'p'):
        texto = ''.join(paragrafo.itertext()).strip()
        if texto:
            linhas.append(texto)
    if not linhas:
        linhas = [t for t in raiz.itertext() if t.strip()]
    return '\n'.join(linhas), 'odf'


def _rtf(dados: bytes) -> tuple:
    texto = dados.decode('latin-1', 'replace')
    texto = re.sub(r'\\u(-?\d+)\??', lambda m: chr(int(m.group(1)) % 65536), texto)
    texto = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode('latin-1'), texto)
    texto = re.sub(r'\\par[d]?', '\n', texto)
    texto = re.sub(r'\\[a-zA-Z]+-?\d* ?', '', texto)
    texto = texto.replace('{', '').replace('}', '')
    return texto, 'rtf'


class _HTMLTexto(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes = []
        self._ignorar = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript', 'svg'):
            self._ignorar += 1
        elif tag in ('p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.partes.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'svg') and self._ignorar:
            self._ignorar -= 1
        elif tag in ('p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.partes.append('\n')

    def handle_data(self, data):
        if not self._ignorar:
            self.partes.append(data)


def _html(dados: bytes) -> tuple:
    texto, _cod = _decodificar(dados)
    if texto is None:
        texto = dados.decode('utf-8', 'replace')
    parser = _HTMLTexto()
    try:
        parser.feed(texto)
    except Exception:  # noqa: BLE001
        return re.sub(r'<[^>]+>', ' ', texto), 'html'
    return ''.join(parser.partes), 'html'


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _pdf_com_pypdf(caminho: Path) -> str:
    from pypdf import PdfReader  # importado de data/vendor no executável empacotado

    leitor = PdfReader(str(caminho))
    partes = []
    for numero, pagina in enumerate(leitor.pages[:300], start=1):
        try:
            texto = pagina.extract_text() or ''
        except Exception:  # noqa: BLE001 - uma página quebrada não invalida o PDF
            texto = ''
        if texto.strip():
            partes.append('## Página {}\n{}'.format(numero, texto.strip()))
    return '\n\n'.join(partes)


def _pdf_simples(dados: bytes) -> str:
    """Extrator de reserva para PDFs de texto (FlateDecode + operadores Tj/TJ)."""
    partes = []
    for bruto in re.findall(rb'stream\r?\n(.*?)\r?\nendstream', dados, re.S):
        conteudo = None
        for tentativa in (zlib.decompress,):
            try:
                conteudo = tentativa(bruto)
                break
            except zlib.error:
                continue
        if conteudo is None:
            continue
        try:
            texto = conteudo.decode('latin-1', 'replace')
        except Exception:  # noqa: BLE001
            continue
        pedacos = []
        for achado in re.finditer(r'\((?:[^()\\]|\\.)*\)\s*Tj|\[(?:[^\[\]]|\\.)*\]\s*TJ', texto):
            trecho = achado.group(0)
            for literal in re.finditer(r'\((?:[^()\\]|\\.)*\)', trecho):
                s = literal.group(0)[1:-1]
                s = re.sub(r'\\([nrtbf()\\])', lambda m: {
                    'n': '\n', 'r': '\r', 't': '\t', 'b': '', 'f': '',
                    '(': '(', ')': ')', '\\': '\\'}.get(m.group(1), m.group(1)), s)
                s = re.sub(r'\\([0-7]{1,3})', lambda m: chr(int(m.group(1), 8)), s)
                pedacos.append(s)
        if pedacos:
            partes.append(' '.join(pedacos))
    return '\n'.join(partes)


def _pdf(caminho: Path) -> tuple:
    erros = []
    try:
        texto = _pdf_com_pypdf(caminho)
        if texto.strip():
            return texto, 'pdf (pypdf)'
        erros.append('pypdf não encontrou texto')
    except Exception as e:  # noqa: BLE001
        erros.append('pypdf: {}'.format(str(e)[:120]))
    try:
        texto = _pdf_simples(caminho.read_bytes())
        if texto.strip():
            return texto, 'pdf (extrator interno)'
        erros.append('extrator interno não encontrou texto')
    except Exception as e:  # noqa: BLE001
        erros.append('extrator interno: {}'.format(str(e)[:120]))
    return '', 'pdf (sem texto: {})'.format('; '.join(erros)[:300])


# ---------------------------------------------------------------------------
# Extração principal
# ---------------------------------------------------------------------------

def extrair_texto(caminho) -> dict:
    """Extrai texto de um arquivo. Nunca levanta exceção."""
    caminho = Path(caminho)
    extensao = caminho.suffix.lower()
    try:
        dados = caminho.read_bytes()
    except OSError as e:
        return {'ok': False, 'texto': '', 'chars': 0, 'metodo': '',
                'erro': 'não foi possível ler o arquivo: {}'.format(e)}
    try:
        if extensao == '.pdf':
            texto, metodo = _pdf(caminho)
        elif extensao in ('.docx', '.docm'):
            texto, metodo = _docx(caminho)
        elif extensao in ('.xlsx', '.xlsm'):
            texto, metodo = _xlsx(caminho)
        elif extensao in ('.pptx', '.pptm'):
            texto, metodo = _pptx(caminho)
        elif extensao in ('.doc', '.xls', '.ppt'):
            from backend import office_legado
            texto, metodo, erro = office_legado.extrair(caminho)
            if erro:
                return {'ok': False, 'texto': '', 'chars': 0, 'metodo': 'office',
                        'erro': erro}
        elif extensao in ('.odt', '.ods', '.odp', '.odg'):
            texto, metodo = _odf(caminho)
        elif extensao == '.rtf':
            texto, metodo = _rtf(dados)
        elif extensao in ('.html', '.htm'):
            texto, metodo = _html(dados)
        elif extensao in _EXT_IMAGEM:
            from backend import ocr_visao
            leitura = ocr_visao.ler_texto(caminho)
            if not leitura.get('ok'):
                return {'ok': False, 'texto': '', 'chars': 0, 'metodo': 'ocr',
                        'erro': leitura.get('erro') or 'OCR não conseguiu ler a imagem'}
            texto, metodo = leitura.get('texto') or '', 'ocr (imagem)'
        elif extensao in _EXT_TEXTO or extensao == '':
            texto, codificacao = _decodificar(dados)
            if texto is None:
                return {'ok': False, 'texto': '', 'chars': 0, 'metodo': '',
                        'erro': 'o arquivo não parece ser texto legível'}
            metodo = 'texto ({})'.format(codificacao or 'utf-8')
        else:
            # Sem extensão conhecida: tenta como texto antes de desistir.
            texto, codificacao = _decodificar(dados)
            if texto is not None:
                metodo = 'texto ({})'.format(codificacao or 'utf-8')
            elif extensao in ('.doc', '.xls', '.ppt'):
                return {'ok': False, 'texto': '', 'chars': 0, 'metodo': '',
                        'erro': 'o Microsoft Office não está disponível para converter o '
                                'formato antigo; salve como .docx/.xlsx/.pptx e anexe de novo'}
            else:
                return {'ok': False, 'texto': '', 'chars': 0, 'metodo': '',
                        'erro': 'formato não suportado para extração automática de texto'}
        texto = _limpar_texto(texto)
        if not texto:
            return {'ok': False, 'texto': '', 'chars': 0, 'metodo': metodo,
                    'erro': 'o arquivo foi lido, mas não contém texto extraível '
                            '(pode ser digitalizado; tente enviar imagens/OCR)'}
        return {'ok': True, 'texto': texto, 'chars': len(texto), 'metodo': metodo, 'erro': ''}
    except Exception as e:  # noqa: BLE001 - anexo nunca derruba a conversa
        return {'ok': False, 'texto': '', 'chars': 0, 'metodo': extensao.lstrip('.'),
                'erro': '{}: {}'.format(type(e).__name__, str(e)[:300])}


# ---------------------------------------------------------------------------
# Armazenamento
# ---------------------------------------------------------------------------

def _pasta(anexo_id: str) -> Path | None:
    if not _RE_ID.match(str(anexo_id or '')):
        return None
    return DIR / str(anexo_id)


def _meta(anexo_id: str) -> dict | None:
    pasta = _pasta(anexo_id)
    if not pasta:
        return None
    try:
        meta = json.loads((pasta / 'meta.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def salvar(nome: str, dados: bytes, origem: str = 'chat') -> dict:
    """Guarda um anexo e extrai o texto. Devolve o descritor para a interface."""
    if not isinstance(dados, (bytes, bytearray)) or not dados:
        return {'ok': False, 'erro': 'arquivo vazio'}
    if len(dados) > LIMITE_BYTES:
        return {'ok': False,
                'erro': 'arquivo acima do limite de {} MB'.format(LIMITE_BYTES // (1024 * 1024))}
    DIR.mkdir(parents=True, exist_ok=True)
    anexo_id = uuid.uuid4().hex[:14]
    nome_limpo = _limpar_nome(nome)
    pasta = DIR / anexo_id
    pasta.mkdir(parents=True, exist_ok=True)
    try:
        original = pasta / ('original' + (Path(nome_limpo).suffix.lower() or '.bin'))
        original.write_bytes(bytes(dados))
    except OSError as e:
        shutil.rmtree(pasta, ignore_errors=True)
        return {'ok': False, 'erro': 'não foi possível gravar o anexo: {}'.format(e)}

    extracao = extrair_texto(original)
    texto = extracao.get('texto') or ''
    try:
        (pasta / 'texto.txt').write_text(texto, encoding='utf-8')
    except OSError:
        pass
    meta = {
        'id': anexo_id,
        'nome': nome_limpo,
        'ext': Path(nome_limpo).suffix.lower(),
        'tamanho': len(dados),
        'chars': len(texto),
        'extraido': bool(extracao.get('ok')),
        'metodo': extracao.get('metodo') or '',
        'erro': extracao.get('erro') or '',
        'origem': origem,
        'criado': time.time(),
    }
    try:
        (pasta / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                         encoding='utf-8')
    except OSError:
        pass
    saida = {'ok': True, 'anexo': meta, 'preview': texto[:800]}
    if not extracao.get('ok'):
        saida['aviso'] = extracao.get('erro') or 'não foi possível extrair texto'
    return saida


def descrever(ids) -> list:
    """Metadados públicos dos anexos (sem carregar o texto inteiro)."""
    metas = []
    for anexo_id in ids or []:
        meta = _meta(anexo_id)
        if not meta:
            continue
        metas.append({k: meta.get(k) for k in
                      ('id', 'nome', 'ext', 'tamanho', 'chars', 'extraido', 'metodo', 'erro')})
    return metas


def obter_texto(anexo_id: str) -> dict:
    pasta = _pasta(anexo_id)
    if not pasta:
        return {'ok': False, 'texto': '', 'erro': 'anexo inválido'}
    meta = _meta(anexo_id) or {}
    try:
        texto = (pasta / 'texto.txt').read_text(encoding='utf-8')
    except OSError:
        texto = ''
    return {'ok': True, 'texto': texto, 'meta': meta}


def obter_arquivo(anexo_id: str) -> tuple:
    """Devolve (caminho, nome) do arquivo original para download."""
    pasta = _pasta(anexo_id)
    if not pasta:
        return None, ''
    meta = _meta(anexo_id) or {}
    try:
        originais = list(pasta.glob('original*'))
    except OSError:
        originais = []
    if not originais:
        return None, ''
    return originais[0], meta.get('nome') or originais[0].name


def remover(anexo_id: str) -> dict:
    pasta = _pasta(anexo_id)
    if not pasta or not pasta.exists():
        return {'ok': False, 'erro': 'anexo não encontrado'}
    shutil.rmtree(pasta, ignore_errors=True)
    return {'ok': True}


def texto_para_prompt(ids, max_por=LIMITE_TEXTO_POR_ANEXO, max_total=LIMITE_TEXTO_TOTAL) -> dict:
    """Monta o bloco de contexto dos anexos para a IA e devolve os descritores."""
    blocos = []
    metas = []
    restante = max_total
    for anexo_id in ids or []:
        leitura = obter_texto(anexo_id)
        if not leitura.get('ok'):
            continue
        meta = leitura.get('meta') or {}
        texto = leitura.get('texto') or ''
        metas.append({k: meta.get(k) for k in
                      ('id', 'nome', 'ext', 'tamanho', 'chars', 'extraido', 'metodo', 'erro')})
        if not texto:
            blocos.append('### {} ({}): sem texto extraível{}'.format(
                meta.get('nome') or anexo_id, meta.get('ext') or '',
                (' — ' + (meta.get('erro') or '')) if meta.get('erro') else ''))
            continue
        corte = min(len(texto), max_por, max(0, restante))
        if corte <= 0:
            blocos.append('### {}: conteúdo omitido (limite de contexto atingido)'.format(
                meta.get('nome') or anexo_id))
            continue
        trecho = texto[:corte]
        restante -= corte
        sufixo = '' if corte >= len(texto) else '\n[... trecho truncado ...]'
        blocos.append('### Documento anexado: {} ({}, {} caracteres)\n{}{}'.format(
            meta.get('nome') or anexo_id, meta.get('metodo') or meta.get('ext') or '',
            meta.get('chars') or len(texto), trecho, sufixo))
    if not blocos:
        return {'ok': False, 'texto': '', 'metas': metas}
    return {'ok': True, 'texto': '\n\n'.join(blocos), 'metas': metas}


def limpar_antigos(dias: int = 30) -> int:
    """Remove anexos mais antigos que `dias` (usado por limpeza opcional)."""
    if not DIR.exists():
        return 0
    limite = time.time() - dias * 86400
    removidos = 0
    for pasta in DIR.iterdir():
        if not pasta.is_dir() or not _RE_ID.match(pasta.name):
            continue
        meta = _meta(pasta.name) or {}
        if float(meta.get('criado') or 0) and float(meta['criado']) < limite:
            shutil.rmtree(pasta, ignore_errors=True)
            removidos += 1
    return removidos


def testar() -> dict:
    """Autoteste offline: extração de texto, CSV, DOCX/XLSX sintéticos e limites."""
    import tempfile
    resultados = {}
    pasta = Path(tempfile.mkdtemp(prefix='art_anexos_'))
    try:
        txt = pasta / 'amostra.txt'
        txt.write_text('Olá Art!\nSegunda linha com acentuação.', encoding='utf-8')
        resultados['txt'] = extrair_texto(txt).get('ok')
        csv = pasta / 'dados.csv'
        csv.write_text('nome,valor\nA,1\nB,2\n', encoding='utf-8')
        resultados['csv'] = extrair_texto(csv).get('ok')
        docx = pasta / 'amostra.docx'
        with zipfile.ZipFile(docx, 'w') as z:
            z.writestr('word/document.xml',
                       '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                       '<w:body><w:p><w:r><w:t>Documento de teste</w:t></w:r></w:p></w:body></w:document>')
        resultados['docx'] = extrair_texto(docx).get('ok')
        xlsx = pasta / 'amostra.xlsx'
        with zipfile.ZipFile(xlsx, 'w') as z:
            z.writestr('xl/workbook.xml',
                       '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<sheets><sheet name="Dados"/></sheets></workbook>')
            z.writestr('xl/worksheets/sheet1.xml',
                       '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<sheetData><row><c t="inlineStr"><is><t>Receita</t></is></c>'
                       '<c><v>123</v></c></row></sheetData></worksheet>')
        resultados['xlsx'] = extrair_texto(xlsx).get('ok')
        resultado = salvar('teste.txt', b'conteudo de teste')
        resultados['salvar'] = bool(resultado.get('ok') and resultado['anexo']['chars'] > 0)
        bloco = texto_para_prompt([resultado['anexo']['id']]) if resultado.get('ok') else {}
        resultados['prompt'] = bool(bloco.get('ok') and 'Documento anexado' in bloco.get('texto', ''))
        if resultado.get('ok'):
            remover(resultado['anexo']['id'])
        return {'ok': all(resultados.values()), 'checks': resultados}
    finally:
        shutil.rmtree(pasta, ignore_errors=True)
