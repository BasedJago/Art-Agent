import ast, base64, configparser, importlib.util, json, os, secrets, socket, sqlite3, subprocess, sys, threading, time, unicodedata, urllib.request, urllib.error, urllib.parse, html, re, traceback, atexit, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from backend import ferramentas

# Bibliotecas instaladas pelo próprio Art ficam em data/vendor e entram no path
# antes de qualquer import opcional (playwright, trafilatura, etc.).
ferramentas.garantir_vendor_no_path()

from backend.prompt import ensure_prompts, merge_prompts, PROMPTS as DEFAULT_PROMPTS
from backend import paths, navegador, pensador, pesquisa as servico_pesquisa

# As APIs agora vivem em data/API (paths.configurar_importacao já rodou acima).
try:
    import esforco_cognitivo  # noqa: E402
    import pesquisa_avancada  # noqa: E402
    import raciocinio_estruturado  # noqa: E402
    import rethinking_api  # noqa: E402
except ModuleNotFoundError as _falta:
    raise RuntimeError(
        'As APIs nativas não foram encontradas em {} (faltou "{}"). '
        'Inclua a pasta data no pacote (--add-data "data;data") ou restaure '
        'os arquivos em data/API.'.format(paths.api_dir(), getattr(_falta, 'name', '?'))
    ) from _falta

ROOT = paths.RAIZ
DATA = paths.data_dir()
API_DIR = paths.api_dir()
SKILLS_DIR = paths.skills_dir()
DB = DATA / 'data.db'; CONFIG = DATA / 'config.ini'; PROMPTS = DATA / 'prompts.json'; LOG_PATH = DATA / 'log.txt'
_log_lock = threading.Lock()
_log_closed = False
_jobs_lock = threading.Lock()
_config_lock = threading.Lock()
_jobs = {}
_chat_epoch = 0

# ---------------------------------------------------------------------------
# Auditoria das requisições do programa (vai para "Pensamento > Requisições")
# ---------------------------------------------------------------------------

_AUDIT = threading.local()
_AUDIT_MAX = 18


def _auditoria_iniciar():
    _AUDIT.requisicoes = []
    _AUDIT.rotulo = 'modelo'


def _auditoria_rotulo(rotulo):
    _AUDIT.rotulo = str(rotulo or 'modelo')[:90]


def _auditoria_registrar(tipo, descricao, resposta='', erro='', segundos=None):
    """Guarda uma requisição do programa e a resposta obtida (na thread atual)."""
    lista = getattr(_AUDIT, 'requisicoes', None)
    if lista is None:
        return
    try:
        seg = round(float(segundos), 2) if segundos is not None else None
    except (TypeError, ValueError):
        seg = None
    lista.append({
        'tipo': str(tipo or 'requisição')[:90],
        'descricao': str(descricao or '')[:2200],
        'resposta': str(resposta or '')[:5000],
        'erro': str(erro or '')[:600],
        'segundos': seg,
        'quando': time.time(),
    })
    if len(lista) > _AUDIT_MAX:
        del lista[:-_AUDIT_MAX]


def _auditoria_coletar():
    return list(getattr(_AUDIT, 'requisicoes', []) or [])


def _resumir_pedido_ia(messages):
    """Versão curta do que foi pedido ao modelo (para a interface)."""
    partes = []
    for mensagem in (messages or [])[-3:]:
        papel = str(mensagem.get('role') or '')
        conteudo = str(mensagem.get('content') or '')
        if papel == 'system':
            partes.append('sistema: ' + conteudo[:600])
        else:
            partes.append('{}: {}'.format(papel, conteudo[:1800]))
    return '\n\n'.join(partes)[:4000]


def begin_session_log():
    global _log_closed
    _log_closed = False
    LOG_PATH.write_text('', encoding='utf-8')
    atexit.register(close_session_log)
    log_event('INFO', 'session', 'Sessão iniciada.')

def close_session_log():
    global _log_closed
    with _log_lock:
        if _log_closed: return
        _log_closed = True
        try: LOG_PATH.unlink(missing_ok=True)
        except OSError: pass

def log_event(level, source, message, details=None):
    if _log_closed: return
    now=time.strftime('%Y-%m-%d %H:%M:%S')
    block=f'[{now}] {level} | {source} | {message}\n'
    if details: block += str(details).rstrip()+'\n'
    try:
        with _log_lock:
            if not _log_closed:
                with LOG_PATH.open('a',encoding='utf-8') as f: f.write(block)
    except OSError: pass

def log_exception(source, error):
    log_event('ERROR',source,str(error),traceback.format_exc())

begin_session_log()
ensure_prompts(PROMPTS)
try:
    merge_prompts(PROMPTS)
except Exception as _e:
    log_exception('prompts.merge', _e)

def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    global _db_pronto
    if not _db_pronto:
        with _db_lock:
            if not _db_pronto:
                _garantir_esquema(c)
                _db_pronto = True
    return c

_db_lock = threading.Lock()
_db_pronto = False


def _garantir_esquema(c):
    """Cria e migra o banco: mensagens passam a viver dentro de conversas."""
    c.execute('CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, role TEXT, content TEXT, created REAL)')
    c.execute('CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY, content TEXT UNIQUE, created REAL)')
    c.execute("CREATE TABLE IF NOT EXISTS message_meta(message_id INTEGER PRIMARY KEY, meta TEXT NOT NULL DEFAULT '{}')")
    c.execute(
        'CREATE TABLE IF NOT EXISTS conversations('
        'id INTEGER PRIMARY KEY, title TEXT, created REAL, updated REAL, '
        "effort_mode TEXT NOT NULL DEFAULT 'auto', effort_level INTEGER NOT NULL DEFAULT 0)"
    )
    colunas = {linha[1] for linha in c.execute('PRAGMA table_info(messages)')}
    if 'conversation_id' not in colunas:
        try:
            c.execute('ALTER TABLE messages ADD COLUMN conversation_id INTEGER')
        except sqlite3.OperationalError:
            pass
    colunas_conv = {linha[1] for linha in c.execute('PRAGMA table_info(conversations)')}
    if 'workspace_path' not in colunas_conv:
        try:
            c.execute("ALTER TABLE conversations ADD COLUMN workspace_path TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
    c.execute('CREATE INDEX IF NOT EXISTS idx_messages_conversa ON messages(conversation_id, id)')
    if not c.execute('SELECT 1 FROM conversations LIMIT 1').fetchone():
        agora = time.time()
        cur = c.execute(
            'INSERT INTO conversations(title,created,updated,effort_mode,effort_level) VALUES(?,?,?,?,?)',
            ('Conversa inicial', agora, agora, 'auto', 0),
        )
        padrao = cur.lastrowid
    else:
        padrao = c.execute('SELECT MIN(id) FROM conversations').fetchone()[0]
    c.execute('UPDATE messages SET conversation_id=? WHERE conversation_id IS NULL', (padrao,))
    c.commit()


def _fmt_conversa(row):
    chaves = row.keys()
    return {
        'id': int(row['id']),
        'title': (row['title'] or 'Nova conversa').strip() or 'Nova conversa',
        'created': float(row['created'] or 0),
        'updated': float(row['updated'] or 0),
        'effort_mode': esforco_cognitivo.modo_valido(row['effort_mode'] or 'auto'),
        'effort_level': int(row['effort_level'] or 0),
        'workspace': (str(row['workspace_path'] or '') if 'workspace_path' in chaves else ''),
        'message_count': int(row['message_count'] or 0) if 'message_count' in chaves else 0,
    }


def listar_conversas(c):
    linhas = c.execute(
        'SELECT cv.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=cv.id) AS message_count '
        'FROM conversations cv ORDER BY cv.updated DESC, cv.id DESC'
    ).fetchall()
    return [_fmt_conversa(linha) for linha in linhas]


def obter_conversa(c, conversation_id):
    if conversation_id in (None, '', 0, '0'):
        return None
    try:
        cid = int(conversation_id)
    except (TypeError, ValueError):
        return None
    linha = c.execute(
        'SELECT cv.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=cv.id) AS message_count '
        'FROM conversations cv WHERE cv.id=?', (cid,)
    ).fetchone()
    return _fmt_conversa(linha) if linha else None


def criar_conversa(c, titulo='Nova conversa'):
    agora = time.time()
    cur = c.execute(
        'INSERT INTO conversations(title,created,updated,effort_mode,effort_level) VALUES(?,?,?,?,?)',
        ((titulo or 'Nova conversa').strip()[:120] or 'Nova conversa', agora, agora, 'auto', 0),
    )
    c.commit()
    return obter_conversa(c, cur.lastrowid)


def atualizar_conversa(c, conversation_id, titulo=None, effort_mode=None, workspace=None):
    conversa = obter_conversa(c, conversation_id)
    if not conversa:
        return None
    campos, valores = [], []
    if titulo is not None:
        campos.append('title=?')
        valores.append((str(titulo).strip()[:120] or 'Nova conversa'))
    if effort_mode is not None:
        campos.append('effort_mode=?')
        valores.append(esforco_cognitivo.modo_valido(effort_mode))
    if workspace is not None:
        campos.append('workspace_path=?')
        valores.append(str(workspace).strip()[:2000])
    if campos:
        campos.append('updated=?')
        valores.append(time.time())
        valores.append(conversa['id'])
        c.execute('UPDATE conversations SET {} WHERE id=?'.format(', '.join(campos)), valores)
        c.commit()
    return obter_conversa(c, conversa['id'])


def apagar_conversa(c, conversation_id):
    """Apaga uma conversa. Se era a última, cria uma "Conversa inicial" vazia.

    Devolve ``(conversas_restantes, recriada)``.
    """
    conversa = obter_conversa(c, conversation_id)
    if not conversa:
        return None, False
    c.execute('DELETE FROM message_meta WHERE message_id IN '
              '(SELECT id FROM messages WHERE conversation_id=?)', (conversa['id'],))
    c.execute('DELETE FROM messages WHERE conversation_id=?', (conversa['id'],))
    c.execute('DELETE FROM conversations WHERE id=?', (conversa['id'],))
    c.commit()
    restantes = listar_conversas(c)
    recriada = False
    if not restantes:
        restantes = [criar_conversa(c, 'Conversa inicial')]
        recriada = True
    return restantes, recriada


def _resolver_conversa(c, conversation_id=None):
    conversa = obter_conversa(c, conversation_id)
    if conversa:
        return conversa
    conversas = listar_conversas(c)
    return conversas[0] if conversas else criar_conversa(c, 'Conversa inicial')


def _titulo_da_mensagem(texto):
    limpo = re.sub(r'[#*_`>\[\]()]+', ' ', str(texto or '')).strip()
    limpo = re.sub(r'\s+', ' ', limpo)
    return limpo[:70].strip() or 'Nova conversa'


def tocar_conversa(c, conversation_id, titulo=None, nivel=None):
    """Marca a conversa como usada agora (ordena a lista) e guarda o nível."""
    agora = time.time()
    c.execute('UPDATE conversations SET updated=? WHERE id=?', (agora, conversation_id))
    if titulo:
        atual = obter_conversa(c, conversation_id)
        if atual and atual['title'] in ('Nova conversa', ''):
            c.execute('UPDATE conversations SET title=? WHERE id=?', (titulo, conversation_id))
    if nivel:
        c.execute('UPDATE conversations SET effort_level=? WHERE id=?', (int(nivel), conversation_id))
    c.commit()


db().close()


# ---------------------------------------------------------------------------
# Workspace: uma pasta por conversa
# ---------------------------------------------------------------------------

def _workspace_caminho(valor):
    """Normaliza o caminho do Workspace ('' quando vazio/inválido)."""
    texto = str(valor or '').strip()
    if not texto:
        return ''
    try:
        caminho = Path(texto).expanduser()
        if not caminho.is_absolute():
            return ''
        caminho = caminho.resolve()
    except OSError:
        return ''
    return str(caminho) if caminho.is_dir() else ''


def _workspace_arvore(caminho, profundidade=2, limite=200):
    """Tree resumida (profundidade limitada) para mostrar na interface."""
    raiz = Path(caminho)
    itens = []
    try:
        for atual, pastas, arquivos in os.walk(raiz):
            nivel = len(Path(atual).relative_to(raiz).parts)
            for nome in sorted(pastas) + sorted(arquivos):
                item = Path(atual) / nome
                try:
                    estado = item.stat()
                except OSError:
                    continue
                itens.append({
                    'nome': nome,
                    'caminho': item.relative_to(raiz).as_posix(),
                    'tipo': 'pasta' if item.is_dir() else 'arquivo',
                    'tamanho': 0 if item.is_dir() else estado.st_size,
                    'modificado': estado.st_mtime,
                })
                if len(itens) >= limite:
                    break
            if len(itens) >= limite or nivel + 1 >= max(1, profundidade):
                pastas[:] = []
            if len(itens) >= limite:
                break
    except OSError:
        pass
    return itens


def _workspace_resumo(conversa):
    caminho = _workspace_caminho((conversa or {}).get('workspace'))
    if not caminho:
        return {'caminho': '', 'ativo': False, 'nome': '', 'existe': False, 'itens': []}
    raiz = Path(caminho)
    return {
        'caminho': caminho,
        'ativo': True,
        'nome': raiz.name,
        'existe': raiz.is_dir(),
        'itens': _workspace_arvore(caminho) if raiz.is_dir() else [],
    }


def _workspace_contexto(conversa):
    """Registra o Workspace da conversa no contexto da thread atual."""
    try:
        from backend import workspace_context
    except Exception:  # noqa: BLE001
        return ''
    caminho = _workspace_caminho((conversa or {}).get('workspace'))
    workspace_context.definir(caminho)
    return caminho


def _selecionar_pasta_windows():
    """Abre o seletor de pasta do Windows no próprio PC. Devolve o caminho ou ''."""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms | Out-Null; "
        "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$f.Description = 'Escolha a pasta do Workspace do Art'; "
        "$f.ShowNewFolderButton = $true; "
        "if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
        "[Console]::Out.Write($f.SelectedPath) }"
    )
    try:
        proc = subprocess.run(
            ['powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass',
             '-Command', script],
            capture_output=True, text=True, timeout=300,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except Exception as e:  # noqa: BLE001
        log_exception('workspace.selecionar', e)
        return ''
    return _workspace_caminho((proc.stdout or '').strip())

def _read_config_unlocked():
    p = configparser.ConfigParser(interpolation=None)
    if CONFIG.exists():
        p.read(CONFIG, encoding='utf-8-sig')
    for section in ('ai', 'app', 'permissoes'):
        if not p.has_section(section):
            p.add_section(section)
    return p

def _write_config_unlocked(p):
    tmp = CONFIG.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        p.write(f)
    os.replace(tmp, CONFIG)

def config():
    with _config_lock:
        return _read_config_unlocked()

def flag(p, chave, fallback='0'):
    """Lê um booleano do config.ini de forma tolerante."""
    valor = p.get('app', chave, fallback=fallback).strip().lower()
    return valor in ('1', 'true', 'sim', 'yes', 'on')

def ler_permissoes():
    p = config()
    return dict(p.items('permissoes')) if p.has_section('permissoes') else {}

def salvar_permissao(chave, valor):
    with _config_lock:
        p = _read_config_unlocked()
        p.set('permissoes', str(chave), str(valor))
        _write_config_unlocked(p)

# ---------------------------------------------------------------------------
# Rede: onde escutar e quem pode entrar
# ---------------------------------------------------------------------------

HOST_PADRAO = '0.0.0.0'
PORTA_API_PADRAO = 8765
PORTA_UI_PADRAO = 8766

_ACESSO_LOCK = threading.Lock()
_FALHAS_ACESSO = {}


def salvar_app(chave, valor):
    with _config_lock:
        p = _read_config_unlocked()
        p.set('app', str(chave), str(valor))
        _write_config_unlocked(p)


def _texto_app(chave, padrao=''):
    return (config().get('app', chave, fallback=padrao) or padrao).strip()


def host_bind():
    """Endereço onde os dois servidores escutam. `0.0.0.0` = toda a rede."""
    valor = _texto_app('host', HOST_PADRAO) or HOST_PADRAO
    return valor


def porta_api():
    try:
        return int(_texto_app('porta_api', str(PORTA_API_PADRAO)) or PORTA_API_PADRAO)
    except ValueError:
        return PORTA_API_PADRAO


def porta_ui():
    try:
        return int(_texto_app('porta_ui', str(PORTA_UI_PADRAO)) or PORTA_UI_PADRAO)
    except ValueError:
        return PORTA_UI_PADRAO


def exigir_codigo():
    """Fora do próprio computador, exigir o código de acesso."""
    return flag(config(), 'exigir_codigo', '1')


def codigo_acesso():
    """Código de 6 dígitos usado por celulares/outros PCs na mesma rede."""
    codigo = _texto_app('acesso_codigo', '')
    if codigo:
        return codigo
    codigo = '{:06d}'.format(secrets.randbelow(1000000))
    try:
        salvar_app('acesso_codigo', codigo)
    except OSError as e:
        log_exception('rede.codigo', e)
    return codigo


def novo_codigo_acesso():
    codigo = '{:06d}'.format(secrets.randbelow(1000000))
    salvar_app('acesso_codigo', codigo)
    with _ACESSO_LOCK:
        _FALHAS_ACESSO.clear()
    return codigo


def definir_exigir_codigo(ligado):
    salvar_app('exigir_codigo', '1' if ligado else '0')


def ip_local_estimado():
    """IP da interface usada para sair para a rede (não envia nada de fato)."""
    for destino in (('8.8.8.8', 80), ('1.1.1.1', 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.4)
                s.connect(destino)
                ip = s.getsockname()[0]
                if ip and not ip.startswith('127.'):
                    return ip
        except OSError:
            continue
    return ''


def ips_da_maquina():
    achados = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            achados.add(info[4][0])
    except OSError:
        pass
    estimado = ip_local_estimado()
    if estimado:
        achados.add(estimado)
    return sorted(ip for ip in achados if ip and not ip.startswith(('127.', '169.254.')))


def lan_urls():
    """Endereços para abrir o Art a partir de outro aparelho."""
    host = host_bind()
    if host not in ('0.0.0.0', '::', ''):
        return ['http://{}:{}'.format(host, porta_ui())]
    return ['http://{}:{}'.format(ip, porta_ui()) for ip in ips_da_maquina()]


def rede_info(local=True):
    """Estado da rede para a interface. O código só vai para o próprio PC."""
    return {
        'host': host_bind(),
        'porta_api': porta_api(),
        'porta_ui': porta_ui(),
        'urls': lan_urls(),
        'ips': ips_da_maquina(),
        'exigir_codigo': exigir_codigo(),
        'codigo': codigo_acesso() if local else '',
        'local': bool(local),
    }


def _falhas_recentes(ip):
    agora = time.time()
    with _ACESSO_LOCK:
        marcas = [t for t in _FALHAS_ACESSO.get(ip, []) if agora - t < 60]
        _FALHAS_ACESSO[ip] = marcas
        return marcas


def _bloqueado(ip):
    return len(_falhas_recentes(ip)) >= 10


def registrar_falha_acesso(ip):
    with _ACESSO_LOCK:
        marcas = [t for t in _FALHAS_ACESSO.get(ip, []) if time.time() - t < 60]
        marcas.append(time.time())
        _FALHAS_ACESSO[ip] = marcas
        return len(marcas)

def _extract_py_description(path):
    try:
        src = path.read_text(encoding='utf-8', errors='ignore')
        try:
            doc = ast.get_docstring(ast.parse(src))
            if doc:
                return doc.strip().splitlines()[0].strip()[:200]
        except SyntaxError:
            pass
        for line in src.splitlines():
            s = line.strip()
            if s.startswith('#') and s.lstrip('#').strip():
                return s.lstrip('#').strip()[:200]
            if s:
                break
    except OSError as e:
        log_exception('catalog.apis', e)
    return 'API personalizada criada localmente'

def _extract_py_functions(src):
    funcs = []
    try:
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = [a.arg for a in node.args.posonlyargs + node.args.args]
                if node.args.vararg:
                    args.append('*' + node.args.vararg.arg)
                args.extend(a.arg for a in node.args.kwonlyargs)
                if node.args.kwarg:
                    args.append('**' + node.args.kwarg.arg)
                funcs.append({
                    'name': node.name,
                    'signature': f"{node.name}({', '.join(args)})",
                    'doc': (ast.get_docstring(node) or '').strip(),
                })
    except SyntaxError:
        pass
    return funcs

def _extract_skill_api_refs(content, known_apis):
    refs = []
    seen = set()
    def add(name):
        slug = _slugify_name(name)
        if slug and slug != '__init__' and slug not in seen:
            seen.add(slug)
            refs.append(slug)

    for pattern in (
        r'@api:([a-zA-Z0-9_]+)',
        r'(?<![a-zA-Z0-9_])api:([a-zA-Z0-9_]+)',
        r'(?:backend|data)/API/([a-zA-Z0-9_]+)\.py',
        r'\b([a-zA-Z0-9_]+)\.py\b',
    ):
        for match in re.findall(pattern, content, flags=re.I):
            add(match)

    for line in content.splitlines():
        m = re.match(r'^\s*(?:APIs?(?:\s+relacionadas?)?|Refer[eê]ncias?\s+de\s+API)\s*:\s*(.+)$', line, flags=re.I)
        if m:
            for item in re.split(r'[,;|]+', m.group(1)):
                cleaned = re.sub(r'[`"\'\(\)]', '', item).strip()
                cleaned = re.sub(r'^@?api:', '', cleaned, flags=re.I)
                cleaned = re.sub(r'^(?:backend|data)/API/', '', cleaned, flags=re.I)
                cleaned = re.sub(r'\.py$', '', cleaned, flags=re.I).strip()
                if cleaned:
                    token = cleaned.split()[0]
                    if token:
                        add(token)

    for api_name in known_apis:
        if re.search(rf'\b{re.escape(api_name)}\b', content):
            add(api_name)
    return refs

def _extract_api_prompt(src, name, desc, functions):
    fn_sig = functions[0]['signature'] if functions else f'{name}()'
    fn_name = functions[0]['name'] if functions else 'run'
    default_spec = {
        'rascunho': desc,
        'como_ativar': f'Emita <art_actions>[{{"type": "call_api", "name": "{name}", "function": "{fn_name}", "args": {{}}}}]</art_actions> (assinatura: {fn_sig}).',
        'formato_resposta': 'Retorno direto da função em JSON ou texto.',
        'como_interpretar': 'Leia o valor retornado pela API e apresente o resultado de forma clara ao usuário.',
    }
    try:
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'API_PROMPT' for t in node.targets):
                val = ast.literal_eval(node.value)
                if isinstance(val, dict):
                    return {
                        'rascunho': str(val.get('rascunho') or default_spec['rascunho']).strip(),
                        'como_ativar': str(val.get('como_ativar') or default_spec['como_ativar']).strip(),
                        'formato_resposta': str(val.get('formato_resposta') or default_spec['formato_resposta']).strip(),
                        'como_interpretar': str(val.get('como_interpretar') or default_spec['como_interpretar']).strip(),
                    }
                if isinstance(val, str) and val.strip():
                    default_spec['rascunho'] = val.strip()
                    return default_spec
    except Exception:
        pass
    return default_spec

def _has_api_prompt(code):
    try:
        tree = ast.parse(code)
        return any(
            isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'API_PROMPT' for t in node.targets)
            for node in tree.body
        )
    except SyntaxError:
        return 'API_PROMPT' in code

def _ensure_api_prompt_in_code(code, slug, desc):
    if _has_api_prompt(code):
        return code
    funcs = _extract_py_functions(code)
    spec = _extract_api_prompt(code, slug, desc or 'API personalizada criada localmente', funcs)
    block = 'API_PROMPT = ' + json.dumps(spec, ensure_ascii=False, indent=4) + '\n\n'
    lines = code.splitlines()
    insert_at = 0
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith('#') or s.startswith('import ') or s.startswith('from ') or not s:
            insert_at = i + 1
        else:
            break
    new_lines = lines[:insert_at] + ([block.rstrip()] if insert_at == 0 else ['', block.rstrip()]) + lines[insert_at:]
    return '\n'.join(new_lines).strip()

NATIVE_APIS = {
    'web_search.py': 'Pesquisa web e extração de páginas',
    'files.py': 'Criação de arquivos de texto',
    'fetch_url.py': 'Leitor de páginas web (texto e manchetes)',
    'pesquisa_avancada.py': 'Busca na internet com vários motores e Markdown',
    'raciocinio_estruturado.py': 'Ciclos de pensamento e repensamento',
    'esforco_cognitivo.py': 'Mede o esforço necessário antes de pensar',
    'dependencias.py': 'Instala bibliotecas e programas com sua permissão',
    'rethinking_api.py': 'Repensa e conserta APIs que falharam no autoteste',
    'workspace.py': 'Workspace: cria, lê, edita, move e apaga arquivos/pastas da conversa',
}

def catalog():
    """Lista o conteúdo de `data/API` e `data/skills`.

    Código do programa fica em `backend/`; tudo que o Art cria ou o usuário
    edita fica em `data/`. É essa pasta que aparece na aba Memória.
    """
    skills=[]; apis=[]
    native=NATIVE_APIS
    api_dir=paths.api_dir(); api_dir.mkdir(parents=True,exist_ok=True)
    api_by_name={}
    for path in sorted(api_dir.glob('*.py')):
        if path.name=='__init__.py':
            continue
        try:
            src=path.read_text(encoding='utf-8',errors='ignore')
            mtime=path.stat().st_mtime
        except OSError as e:
            log_exception('catalog.apis',e)
            src=''; mtime=0
        desc=native.get(path.name) or _extract_py_description(path)
        funcs=_extract_py_functions(src)
        entry={
            'name':path.stem,
            'description':desc,
            'native':path.name in native,
            'path':paths.caminho_exibicao(path),
            'content':src,
            'lines':len(src.splitlines()),
            'updated':mtime,
            'functions':funcs,
            'api_prompt':_extract_api_prompt(src,path.stem,desc,funcs),
            'used_by':[],
        }
        apis.append(entry)
        api_by_name[path.stem]=entry

    known_api_names=list(api_by_name.keys())
    skills_dir=paths.skills_dir(); skills_dir.mkdir(parents=True,exist_ok=True)
    for path in sorted(skills_dir.glob('*.md')):
        try:
            raw=path.read_text(encoding='utf-8',errors='ignore')
            mtime=path.stat().st_mtime
        except OSError as e:
            log_exception('catalog.skills',e)
            raw=''; mtime=0
        lines=[line.strip() for line in raw.splitlines() if line.strip()]
        heading=next((line.lstrip('#').strip() for line in lines if line.startswith('#')),'')
        description=next((line for line in lines if not line.startswith('#')),'Skill local')
        linked_apis=_extract_skill_api_refs(raw,known_api_names)
        for api_name in linked_apis:
            if api_name in api_by_name and path.stem not in api_by_name[api_name]['used_by']:
                api_by_name[api_name]['used_by'].append(path.stem)
        skills.append({
            'name':path.stem,
            'title':heading or path.stem.replace('_',' ').title(),
            'description':description,
            'path':paths.caminho_exibicao(path),
            'content':raw,
            'lines':len(raw.splitlines()),
            'updated':mtime,
            'linked_apis':linked_apis,
        })
    return {'skills':skills,'apis':apis}

def prompts():
    try: return json.loads(PROMPTS.read_text(encoding='utf-8-sig'))
    except Exception as e: log_exception('prompts.read',e); return {}

def normalize_api_base(value):
    base=str(value or '').strip().rstrip('/')
    for suffix in ('/chat/completions','/models'):
        if base.lower().endswith(suffix):
            base=base[:-len(suffix)].rstrip('/')
            break
    return base

def fetch_models(base,key):
    base=normalize_api_base(base)
    if not base: raise ValueError('Informe a URL base do provedor.')
    if not key: raise ValueError('Informe uma chave de API antes de atualizar os modelos.')
    if not base.startswith(('https://','http://')): raise ValueError('A URL deve começar com http:// ou https://.')
    d=request_json(base+'/models',headers={'Authorization':'Bearer '+key},timeout=15)
    return [m.get('id') for m in d.get('data',[]) if m.get('id')]

def save_config(data):
    with _config_lock:
        p = _read_config_unlocked()
        for k, v in data.items():
            if v is None:
                continue
            if k == 'base_url':
                v = normalize_api_base(v)
            section = 'ai' if k in ('provider', 'base_url', 'api_key', 'model') else 'app'
            if not p.has_section(section):
                p.add_section(section)
            p.set(section, k, str(v))
        _write_config_unlocked(p)

def request_json(url, body=None, headers=None, timeout=15):
    req=urllib.request.Request(url,data=json.dumps(body).encode() if body is not None else None,headers=headers or {},method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r: return json.loads(r.read().decode('utf-8','replace'))
    except urllib.error.HTTPError as e: raise RuntimeError(f'API retornou HTTP {e.code}: {e.read().decode("utf-8","replace")[:500]}')

def _chamar_modelo(messages, max_tokens=None, permitir_reasoning=False):
    p=config(); base=normalize_api_base(p.get('ai','base_url',fallback='https://api.openai.com/v1')) or 'https://api.openai.com/v1'; key=p.get('ai','api_key',fallback='').strip(); model=p.get('ai','model',fallback='gpt-4o-mini').strip() or 'gpt-4o-mini'
    if not key: raise RuntimeError('Configure sua chave de API em Configurações > IA.')
    if not base.startswith(('https://','http://')): raise RuntimeError('URL base inválida. Use http:// ou https:// em Configurações > IA.')
    payload={'model':model,'messages':messages,'stream':False}
    if max_tokens: payload['max_tokens']=max_tokens
    data=request_json(base+'/chat/completions',payload,{'Authorization':'Bearer '+key,'Content-Type':'application/json'},timeout=120)
    if isinstance(data,dict) and data.get('error'):
        err=data['error']
        raise RuntimeError(err.get('message',str(err)) if isinstance(err,dict) else str(err))
    choices=data.get('choices') if isinstance(data,dict) else None
    if not choices or not isinstance(choices,list): raise RuntimeError('O provedor não retornou nenhuma resposta válida.')
    mensagem=choices[0].get('message') or {}
    content=mensagem.get('content')
    if not isinstance(content,str) or not content.strip():
        # Modelos de raciocínio às vezes devolvem só o bloco de raciocínio.
        if permitir_reasoning:
            content = mensagem.get('reasoning_content') or mensagem.get('reasoning')
    if not isinstance(content,str) or not content.strip():
        motivo = choices[0].get('finish_reason') or 'desconhecido'
        raise RuntimeError(f'O provedor devolveu resposta vazia (finish_reason={motivo}).')
    return content


def ai_chat(messages, stream_callback=None, max_tokens=None, permitir_reasoning=False):
    """Chamada ao modelo com auditoria: pedido, resposta, erro e duração.

    A auditoria fica na thread atual e é anexada ao metadado da resposta em
    "Pensamento > Requisições".
    """
    rotulo = getattr(_AUDIT, 'rotulo', 'modelo')
    inicio = time.time()
    try:
        conteudo = _chamar_modelo(messages, max_tokens=max_tokens,
                                  permitir_reasoning=permitir_reasoning)
    except Exception as e:
        _auditoria_registrar('modelo / ' + rotulo, _resumir_pedido_ia(messages),
                             erro=str(e), segundos=time.time() - inicio)
        raise
    _auditoria_registrar('modelo / ' + rotulo, _resumir_pedido_ia(messages),
                         resposta=conteudo, segundos=time.time() - inicio)
    return conteudo


def _ai_chat_robusto(messages, max_tokens=None, permitir_reasoning=False, tentativas=3):
    """Repete a chamada quando o provedor devolve conteúdo vazio.

    Modelos de raciocínio gastam token pensando e, com `max_tokens` curto,
    devolvem `content` vazio. Aqui a última tentativa libera o raciocínio.
    """
    ultimo_erro = None
    for tentativa in range(tentativas):
        ultima = tentativa == tentativas - 1
        try:
            texto = ai_chat(
                messages,
                max_tokens=None if ultima else max_tokens,
                permitir_reasoning=permitir_reasoning or ultima,
            )
            if texto and texto.strip():
                return texto
            ultimo_erro = RuntimeError('resposta vazia do provedor')
        except Exception as e:
            ultimo_erro = e
        if not ultima:
            time.sleep(0.6 * (tentativa + 1))
    raise RuntimeError(str(ultimo_erro) if ultimo_erro else 'Falha ao obter resposta da IA.')

# Compatibilidade: a API web_search continua exposta com os nomes antigos,
# mas agora delegando ao motor novo (vários buscadores, extração de artigo).
def search_web(q, limite=5):
    descoberta = pesquisa_avancada.apenas_links(q, timeout=12)
    return [{'title': l['titulo'], 'url': l['url']} for l in descoberta['links'][:limite]]

def fetch_page(url):
    """Leitura de página em HTTP puro.

    Esta função é compatibilidade com chamadas antigas. A leitura de conteúdo
    não abre mais o Chromium: ele só entra quando é preciso *interagir* com a
    página (mouse/OCR, em `backend.agente_web.py`).
    """
    artigo = pesquisa_avancada.extrair_artigo(pesquisa_avancada._baixar_pagina(url, 15))
    return artigo['texto'][:14000]

def fetch_pages_parallel(results):
    if not results:
        return []
    def _fetch(item):
        try:
            return {**item, 'content': fetch_page(item['url'])}
        except Exception as e:
            log_exception('search.fetch ' + item.get('url', ''), e)
            return {**item, 'content': '', 'error': str(e)}
    with ThreadPoolExecutor(max_workers=min(5, len(results))) as pool:
        return list(pool.map(_fetch, results))

def _sanitize_sources(raw_sources):
    sources = []
    for source in (raw_sources or [])[:6]:
        url = str(source.get('url', ''))
        if not url.startswith(('https://', 'http://')):
            continue
        sources.append({
            'title': str(source.get('title', 'Página consultada'))[:240],
            'url': url[:2000],
            'content': str(source.get('content', ''))[:4000],
            'error': str(source.get('error', ''))[:500],
            'relevance': source.get('relevance') or source.get('relevancia') or 0,
            'rendered': bool(source.get('rendered') or source.get('renderizado')),
        })
    return sources

# ---------------------------------------------------------------------------
# Recursos usados pela conversa (painel lateral da interface)
# ---------------------------------------------------------------------------

_TIPOS_TAREFA = {
    'create_memory': 'Memória criada',
    'update_memory': 'Memória atualizada',
    'delete_memory': 'Memória removida',
    'create_skill': 'Skill criada',
    'update_skill': 'Skill atualizada',
    'delete_skill': 'Skill removida',
    'create_api': 'API criada',
    'update_api': 'API atualizada',
    'delete_api': 'API removida',
    'call_api': 'API executada',
    'install_python': 'Instalação de biblioteca pedida',
    'install_program': 'Instalação de programa pedida',
    'install_chromium': 'Download do Chromium pedido',
    'delete_memory_all': 'Memórias limpas',
}


def _recursos_vazios():
    return {
        'fontes': [], 'paginas': 0, 'buscas': 0, 'rodadas_pesquisa': 0,
        'passadas_ia': 0, 'apis': [], 'tarefas': [], 'capturas': 0,
        'interacoes': 0, 'segundos': 0.0,
    }


def _fundir_recursos(dest, novo):
    """Junta dois resumos de recursos sem duplicar fontes/APIs."""
    if not isinstance(novo, dict):
        return dest
    urls = {str(f.get('url') or '') for f in dest.get('fontes') or []}
    for fonte in novo.get('fontes') or []:
        url = str(fonte.get('url') or '')
        if url and url not in urls:
            urls.add(url)
            dest['fontes'].append({'title': str(fonte.get('title') or url)[:200], 'url': url})
    for chave in ('paginas', 'buscas', 'rodadas_pesquisa', 'passadas_ia', 'capturas', 'interacoes'):
        try:
            dest[chave] = int(dest.get(chave) or 0) + int(novo.get(chave) or 0)
        except (TypeError, ValueError):
            continue
    try:
        dest['segundos'] = round(float(dest.get('segundos') or 0) + float(novo.get('segundos') or 0), 2)
    except (TypeError, ValueError):
        pass
    for api in novo.get('apis') or []:
        if api and api not in dest['apis']:
            dest['apis'].append(api)
    for tarefa in novo.get('tarefas') or []:
        if tarefa:
            dest['tarefas'].append(tarefa)
    dest['fontes'] = dest['fontes'][:40]
    dest['apis'] = dest['apis'][:40]
    dest['tarefas'] = dest['tarefas'][-60:]
    return dest


def _recursos_da_conversa(c, conversation_id):
    """Agrega, a partir do metadado das respostas, o que a conversa consumiu."""
    recursos = _recursos_vazios()
    if not conversation_id:
        return recursos
    linhas = c.execute(
        'SELECT mm.meta FROM message_meta mm JOIN messages m ON m.id=mm.message_id '
        'WHERE m.conversation_id=? ORDER BY m.id', (conversation_id,)
    ).fetchall()
    for linha in linhas:
        try:
            meta = json.loads(linha['meta'] or '{}')
        except (TypeError, ValueError):
            continue
        if isinstance(meta, dict):
            _fundir_recursos(recursos, meta.get('recursos') or {})
    return recursos


def _tarefa_do_resultado(resultado):
    tipo = str((resultado or {}).get('type') or '').strip().lower()
    if tipo not in _TIPOS_TAREFA:
        return None
    alvo = (resultado.get('name') or resultado.get('alvo') or resultado.get('function') or '')
    rotulo = _TIPOS_TAREFA[tipo]
    if alvo:
        rotulo = '{}: {}'.format(rotulo, str(alvo)[:80])
    return {'tipo': tipo, 'titulo': rotulo, 'ok': bool(resultado.get('ok'))}


def _montar_recursos(pesquisa_info, action_results, rodadas, passadas_ia,
                     capturas, interacoes, segundos):
    """Resumo por resposta: o que foi pesquisado, chamado e criado."""
    recursos = _recursos_vazios()
    info = pesquisa_info or {}
    recursos['buscas'] = int(info.get('buscas') or info.get('rodadas') or 0)
    recursos['rodadas_pesquisa'] = int(info.get('rodadas') or 0)
    recursos['paginas'] = int(info.get('paginas') or 0)
    recursos['passadas_ia'] = int(passadas_ia or 0)
    recursos['segundos'] = round(float(segundos or 0), 2)
    recursos['capturas'] = len(capturas or [])
    recursos['interacoes'] = int(info.get('interacoes') or len(interacoes or []))
    recursos['fontes'] = [
        {'title': str(f.get('title') or f.get('titulo') or f.get('url') or '')[:200],
         'url': str(f.get('url') or '')[:2000]}
        for f in (info.get('fontes') or [])[:20] if str(f.get('url') or '').startswith(('http://', 'https://'))
    ]
    for resultado in action_results or []:
        if not isinstance(resultado, dict):
            continue
        if resultado.get('type') == 'call_api':
            recursos['apis'].append({
                'name': str(resultado.get('name') or ''),
                'function': str(resultado.get('function') or ''),
                'ok': bool(resultado.get('ok')),
            })
        tarefa = _tarefa_do_resultado(resultado)
        if tarefa and tarefa['tipo'] not in ('call_api',):
            recursos['tarefas'].append(tarefa)
    for rodada in rodadas or []:
        if isinstance(rodada, dict):
            recursos['rodadas_pesquisa'] = max(recursos['rodadas_pesquisa'], int(rodada.get('numero') or 0))
    return recursos


# ---------------------------------------------------------------------------
# Interface rica gerada pela IA (<art_ui>)
# ---------------------------------------------------------------------------

_UI_ACOES = {'message', 'link', 'copy', 'modal'}
_UI_ESTILOS = {'primary', 'secondary', 'danger', 'ghost'}
_UI_TONS = {'ok', 'warn', 'bad', 'info'}


def _ui_texto(valor, limite=1500):
    return re.sub(r'\s+', ' ', str(valor or '')).strip()[:limite]


def _normalizar_acao_ui(bruta):
    if not isinstance(bruta, dict):
        return None
    tipo = str(bruta.get('type') or '').strip().lower()
    if tipo not in _UI_ACOES:
        return None
    valor = _ui_texto(bruta.get('value'), 4000)
    if not valor:
        return None
    if tipo == 'link' and not valor.lower().startswith(('http://', 'https://')):
        return None
    return {'type': tipo, 'value': valor}


def _normalizar_botao_ui(bruto):
    if not isinstance(bruto, dict):
        return None
    rotulo = _ui_texto(bruto.get('label'), 90)
    if not rotulo:
        return None
    estilo = str(bruto.get('style') or 'secondary').strip().lower()
    if estilo not in _UI_ESTILOS:
        estilo = 'secondary'
    return {
        'label': rotulo,
        'style': estilo,
        'action': _normalizar_acao_ui(bruto.get('action')),
    }


def _normalizar_ui(bruto):
    """Whitelist do esquema <art_ui>. Qualquer coisa fora do contrato é descartada."""
    if not isinstance(bruto, dict):
        return {}
    componentes = bruto.get('components')
    if isinstance(componentes, dict):
        componentes = [componentes]
    if not isinstance(componentes, list):
        return {}
    saida = []
    for componente in componentes[:12]:
        if not isinstance(componente, dict):
            continue
        tipo = str(componente.get('type') or '').strip().lower()
        if tipo == 'buttons':
            itens = [_normalizar_botao_ui(item) for item in (componente.get('items') or [])[:6]]
            itens = [i for i in itens if i]
            if itens:
                saida.append({'type': 'buttons', 'title': _ui_texto(componente.get('title'), 120),
                              'items': itens})
        elif tipo == 'choices':
            itens = [_normalizar_botao_ui(item) for item in (componente.get('items') or [])[:6]]
            itens = [i for i in itens if i]
            if itens:
                saida.append({'type': 'choices', 'title': _ui_texto(componente.get('title'), 120),
                              'items': itens})
        elif tipo == 'card':
            itens = [_ui_texto(i, 200) for i in (componente.get('items') or [])[:8] if _ui_texto(i)]
            tom = str(componente.get('tone') or 'info').strip().lower()
            saida.append({
                'type': 'card',
                'title': _ui_texto(componente.get('title'), 120),
                'subtitle': _ui_texto(componente.get('subtitle'), 200),
                'text': _ui_texto(componente.get('text'), 1200),
                'badge': _ui_texto(componente.get('badge'), 40),
                'tone': tom if tom in _UI_TONS else 'info',
                'items': itens,
            })
        elif tipo == 'progress':
            try:
                valor = float(componente.get('value') or 0)
            except (TypeError, ValueError):
                valor = 0
            saida.append({'type': 'progress', 'label': _ui_texto(componente.get('label'), 120),
                          'value': max(0.0, min(1.0, valor))})
        elif tipo == 'table':
            cabecalho = [_ui_texto(c, 80) for c in (componente.get('head') or [])[:6]]
            linhas = []
            for linha in (componente.get('rows') or [])[:12]:
                if isinstance(linha, list):
                    linhas.append([_ui_texto(c, 120) for c in linha[:6]])
            if cabecalho and linhas:
                saida.append({'type': 'table', 'head': cabecalho, 'rows': linhas})
        elif tipo == 'divider':
            saida.append({'type': 'divider'})
        elif tipo == 'modal':
            campos = []
            for campo in (componente.get('fields') or [])[:6]:
                if not isinstance(campo, dict):
                    continue
                rotulo = _ui_texto(campo.get('label'), 80)
                if not rotulo:
                    continue
                tipo_campo = str(campo.get('type') or 'text').strip().lower()
                if tipo_campo not in ('text', 'textarea', 'select'):
                    tipo_campo = 'text'
                opcoes = [_ui_texto(o, 80) for o in (campo.get('options') or [])[:12]]
                campos.append({'label': rotulo,
                               'name': _ui_texto(campo.get('name'), 40) or rotulo,
                               'type': tipo_campo, 'options': opcoes})
            botoes = [_normalizar_botao_ui(b) for b in (componente.get('buttons') or [])[:4]]
            botoes = [b for b in botoes if b]
            saida.append({
                'type': 'modal',
                'id': _ui_texto(componente.get('id'), 60) or ('modal-' + uuid.uuid4().hex[:6]),
                'title': _ui_texto(componente.get('title'), 120) or 'Detalhes',
                'text': _ui_texto(componente.get('text'), 4000),
                'fields': campos,
                'buttons': botoes,
            })
    return {'components': saida} if saida else {}


def _extrair_art_ui(texto):
    """Retira os blocos <art_ui> do texto e devolve (texto_limpo, ui_normalizada)."""
    padrao = re.compile(r'<art_ui>\s*(?:```(?:json)?\s*)?([\s\S]*?)(?:\s*```)?\s*</art_ui>', re.I)
    blocos = padrao.findall(texto or '')
    limpo = padrao.sub('', texto or '').strip()
    for bloco in blocos:
        try:
            dados = json.loads(bloco.strip())
        except (TypeError, ValueError):
            continue
        ui = _normalizar_ui(dados)
        if ui:
            return limpo, ui
    return limpo, {}


# ---------------------------------------------------------------------------
# Pesquisa autônoma (nativa, multi-rodada, guiada pelo esforço)
# ---------------------------------------------------------------------------

def _normalizar_pacote_pesquisa(pacote):
    """Aceita o retorno novo (agente_web) e o antigo (pesquisa_e_contextualizar)."""
    pacote = pacote or {}
    if 'resultado' in pacote:
        resultado = pacote.get('resultado') or {}
        return {
            'fontes': pacote.get('fontes') or [],
            'contexto': pacote.get('contexto') or '',
            'rodadas': [],
            'total_rodadas': 1,
            'paginas': len(resultado.get('resultados') or []),
            'buscas': 1,
            'confianca': resultado.get('confianca') or 'baixa',
            'lacunas': resultado.get('lacunas') or [],
            'interacoes': [],
            'capturas': [],
            'diagnostico': resultado.get('diagnostico') or {},
            'resultado': resultado,
            'segundos': pacote.get('segundos') or 0,
        }
    pacote.setdefault('fontes', [])
    pacote.setdefault('contexto', '')
    pacote.setdefault('rodadas', [])
    pacote.setdefault('total_rodadas', len(pacote.get('rodadas') or []) or 1)
    pacote.setdefault('paginas', 0)
    pacote.setdefault('buscas', len(pacote.get('rodadas') or []))
    pacote.setdefault('confianca', 'baixa')
    pacote.setdefault('lacunas', [])
    pacote.setdefault('interacoes', [])
    pacote.setdefault('capturas', [])
    pacote.setdefault('diagnostico', {})
    return pacote


def _pesquisar_autonomo(consulta, nivel=3, historico=None, gerar_consultas=None,
                        permitir_interacao=True, atividade=None, ao_capturar=None,
                        ao_progresso=None):
    try:
        from backend import agente_web
    except ModuleNotFoundError:
        agente_web = None
    if agente_web is not None:
        return agente_web.pesquisar(
            consulta, nivel=nivel, historico=historico, gerar_consultas=gerar_consultas,
            permitir_interacao=permitir_interacao, atividade=atividade,
            ao_capturar=ao_capturar, ao_progresso=ao_progresso,
        )
    pacote = servico_pesquisa.pesquisar_e_contextualizar(
        consulta, max_fontes=5, max_chars_total=12000,
        usar_navegador=False, atividade=atividade, ao_capturar=ao_capturar,
    )
    return _normalizar_pacote_pesquisa(pacote)


def _consultas_de_lacunas(consulta, lacunas, fontes):
    """Transforma lacunas em consultas novas, sem gastar token."""
    termos = [t for t in re.findall(r'[0-9A-Za-zÀ-ÿ]{4,}', consulta or '')][:6]
    consultas = []
    for lacuna in (lacunas or [])[:3]:
        lacuna_limpa = re.sub(r'\s+', ' ', str(lacuna)).strip()
        if not lacuna_limpa:
            continue
        if any(palavra in lacuna_limpa.lower() for palavra in (
                'fonte', 'página', 'pagina', 'termo', 'lacuna', 'orçamento', 'orcamento',
                'cortada', 'truncado')):
            base = ' '.join(termos[:4])
            candidata = (base + ' dados atualizados') if base else ''
        else:
            candidata = ' '.join(termos[:3] + [lacuna_limpa])[:220]
        if candidata and candidata not in consultas:
            consultas.append(candidata)
    if not consultas and fontes:
        consultas.append(' '.join(termos[:5] + ['números oficiais'])[:220])
    return consultas[:2]


def _gerar_consultas_ia(consulta, resumo, lacunas):
    """Pede à IA até 3 consultas novas que ataquem as lacunas (1 requisição curta)."""
    try:
        p_map = prompts()
        sistema = p_map.get('consultas_pesquisa', DEFAULT_PROMPTS['consultas_pesquisa'])
        carga = {
            'pergunta': str(consulta or '')[:800],
            'resumo_do_que_ja_foi_lido': str(resumo or '')[:2500],
            'lacunas': [str(l)[:200] for l in (lacunas or [])[:6]],
        }
        _auditoria_rotulo('consultas de pesquisa')
        resposta = _ai_chat_robusto([
            {'role': 'system', 'content': sistema},
            {'role': 'user', 'content': json.dumps(carga, ensure_ascii=False)},
        ], max_tokens=240)
        achado = re.search(r'\{[\s\S]*\}', resposta or '')
        if not achado:
            return []
        dados = json.loads(achado.group(0))
        consultas = dados.get('consultas') if isinstance(dados, dict) else dados
        return [str(c).strip()[:220] for c in (consultas or []) if str(c).strip()][:3]
    except Exception as e:
        log_exception('pesquisa.consultas_ia', e)
        return []


def _json_do_texto(texto):
    """Extrai o primeiro objeto JSON de uma resposta do modelo."""
    achado = re.search(r'\{[\s\S]*\}', str(texto or ''))
    if not achado:
        return None
    try:
        dados = json.loads(achado.group(0))
    except (TypeError, ValueError):
        return None
    return dados if isinstance(dados, dict) else None


def _verificar_solucao(pergunta, resposta, contexto, plano):
    """A IA verifica, de forma independente, se o pedido foi realmente resolvido.

    É o coração da autonomia persistente do nível 5: em vez de parar na
    primeira resposta plausível, o Art pergunta "resolveu mesmo?" e, quando a
    resposta é não, descobre o que falta e continua.
    """
    try:
        p_map = prompts()
        sistema = p_map.get('verificacao_autonomia', DEFAULT_PROMPTS['verificacao_autonomia'])
        carga = {
            'pedido_original': str(pergunta or '')[:1600],
            'resposta_proposta': str(resposta or '')[:9000],
            'contexto_de_pesquisa': str(contexto or '')[:4000],
            'esforco_atual': int(plano.get('nivel') or 3),
            'modo_do_esforco': 'fixo' if plano.get('manual') else 'automatico',
        }
        _auditoria_rotulo('verificação de conclusão')
        bruto = _ai_chat_robusto([
            {'role': 'system', 'content': sistema},
            {'role': 'user', 'content': json.dumps(carga, ensure_ascii=False)},
        ], max_tokens=500)
        dados = _json_do_texto(bruto) or {}
        try:
            certeza = max(0, min(100, int(float(dados.get('certeza') or 0))))
        except (TypeError, ValueError):
            certeza = 0
        try:
            sugerido = int(float(dados.get('esforco_sugerido') or plano.get('nivel') or 3))
        except (TypeError, ValueError):
            sugerido = int(plano.get('nivel') or 3)
        return {
            'solucionado': bool(dados.get('solucionado')),
            'certeza': certeza,
            'falta': str(dados.get('o_que_falta') or '').strip()[:600],
            'consulta': str(dados.get('consulta_pesquisa') or '').strip()[:240],
            'esforco': max(1, min(5, sugerido)),
            'motivo': str(dados.get('motivo') or '').strip()[:400],
        }
    except Exception as e:  # noqa: BLE001 - verificação é opcional
        log_exception('chat.verificacao', e)
        return None


# ---------------------------------------------------------------------------
# Menções a APIs no texto do usuário (@nome_da_api)
# ---------------------------------------------------------------------------

def _extrair_mencoes_api(texto):
    """Nomes de APIs citados com @ no texto (ignora e-mails e URLs)."""
    vistos, saida = set(), []
    for achado in re.finditer(
            r'(?:^|[\s(,;:\[\]])@([a-zA-Z][a-zA-Z0-9_]{1,60})', str(texto or '')):
        nome = achado.group(1).lower()
        if nome and nome not in vistos:
            vistos.add(nome)
            saida.append(nome)
    return saida[:6]


def _apis_por_nome():
    try:
        return {a['name']: a for a in catalog().get('apis', [])}
    except Exception:  # noqa: BLE001 - catálogo indisponível não derruba o chat
        return {}


def _decidir_acionamento_api(api_info, mensagem, historico=None):
    """Pergunta ao modelo se faz sentido acionar a API e com quais argumentos.

    O programa é quem executa: assim a menção "@api" realmente aciona a API, e
    não depende de o modelo lembrar de emitir o bloco <art_actions>.
    """
    try:
        p_map = prompts()
        sistema = p_map.get('decidir_api', DEFAULT_PROMPTS['decidir_api'])
        funcoes = api_info.get('functions') or []
        carga = {
            'api': api_info.get('name'),
            'descricao': api_info.get('description'),
            'api_prompt': api_info.get('api_prompt') or {},
            'funcoes': [
                {'nome': f.get('name'), 'assinatura': f.get('signature'),
                 'doc': str(f.get('doc') or '')[:300]}
                for f in funcoes[:6]
            ],
            'pedido_do_usuario': str(mensagem or '')[:1600],
            'historico_recente': [
                '{}: {}'.format(m.get('role'), str(m.get('content') or '')[:300])
                for m in (historico or [])[-4:]
            ],
        }
        _auditoria_rotulo('decisão de acionamento de API')
        bruto = _ai_chat_robusto([
            {'role': 'system', 'content': sistema},
            {'role': 'user', 'content': json.dumps(carga, ensure_ascii=False)},
        ], max_tokens=400)
        dados = _json_do_texto(bruto) or {}
        acionar = bool(dados.get('acionar'))
        fn_nome = str(dados.get('function') or '').strip()
        args = dados.get('args')
        if not isinstance(args, dict):
            args = {} if args in (None, '', []) else {'valor': args}
        if acionar and not fn_nome and funcoes:
            fn_nome = str(funcoes[0].get('name') or '')
        return {
            'acionar': acionar,
            'function': fn_nome,
            'args': args,
            'motivo': str(dados.get('motivo') or '').strip()[:400],
        }
    except Exception as e:  # noqa: BLE001 - decisão é opcional
        log_exception('chat.api_mention.decisao', e)
        return None


def _executar_api_direta(slug, funcao, argumentos):
    """Executa a API mencionada e devolve o resultado no formato de ação interna."""
    conexao = None
    try:
        conexao = db()
        return _execute_single_action(
            {'type': 'call_api', 'name': slug, 'function': funcao, 'args': argumentos},
            conexao)
    except Exception as e:  # noqa: BLE001
        log_exception('chat.api_mention.exec', e)
        return {'type': 'call_api', 'name': slug, 'function': funcao, 'ok': False,
                'detail': str(e)[:400]}
    finally:
        if conexao is not None:
            try:
                conexao.close()
            except Exception:  # noqa: BLE001
                pass


def _bloco_resultados_apis(acionamentos):
    """Texto injetado no contexto com o que as APIs mencionadas devolveram."""
    linhas = ['[APIs ACIONADAS A PEDIDO DO USUÁRIO — resultados reais, use como evidência]']
    for item in acionamentos or []:
        nome = item.get('api') or '?'
        funcao = item.get('function') or ''
        if item.get('acionada') and item.get('resultado') is not None:
            payload = json.dumps(item['resultado'], ensure_ascii=False)[:6000]
            linhas.append('- @{}.{} (ok): {}'.format(nome, funcao, payload))
        elif item.get('acionada'):
            linhas.append('- @{}.{} (falhou): {}'.format(
                nome, funcao, str(item.get('erro') or '')[:500]))
        else:
            linhas.append('- @{}: NÃO acionada — {}'.format(
                nome, str(item.get('motivo') or 'não fazia sentido no contexto')[:300]))
    return '\n'.join(linhas)


def _slugify_name(name):
    raw = unicodedata.normalize('NFKD', str(name or '')).encode('ascii', 'ignore').decode('ascii').lower()
    slug = re.sub(r'[^a-z0-9_]+', '_', raw).strip('_')
    return slug[:60]

def _test_api_module(api_path, slug, code, test_code=''):
    compile(code, str(api_path), 'exec')
    nome_modulo = 'art_api_' + slug
    # O autoteste pode chamar a função pelo nome (o normal em código escrito
    # pela IA), então os nomes públicos do módulo entram no escopo do runner.
    runner_script = (
        f"import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location({json.dumps(nome_modulo)}, {json.dumps(str(api_path))})\n"
        f"mod = importlib.util.module_from_spec(spec)\n"
        f"spec.loader.exec_module(mod)\n"
        f"globals().update({{k: v for k, v in vars(mod).items() if not k.startswith('_')}})\n"
    )
    if test_code and str(test_code).strip():
        runner_script += "\n" + str(test_code).strip() + "\n"
    if getattr(sys, 'frozen', False):
        ns = {'__name__': f'__test_{slug}__'}
        exec(compile(code, str(api_path), 'exec'), ns)
        if test_code and str(test_code).strip():
            exec(compile(str(test_code), f'<test_{slug}>', ns), ns)
        return
    ambiente = dict(os.environ)
    ambiente['PYTHONPATH'] = str(API_DIR) + (os.pathsep + ambiente['PYTHONPATH'] if ambiente.get('PYTHONPATH') else '')
    proc = subprocess.run(
        [sys.executable, '-c', runner_script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=25,
        env=ambiente,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f'Código de saída {proc.returncode}').strip()
        raise RuntimeError(err[:1200])

def _max_reparos():
    """Quantas correções automáticas uma API quebrada pode receber."""
    try:
        return max(0, min(6, int(config().get('app', 'reparos_api', fallback='3'))))
    except (ValueError, TypeError):
        return 3


def _reparar_api(slug, api_path, codigo, test_code, erro):
    """Laço de rethinking: insiste até o autoteste passar ou não haver progresso.

    É o "trigger" da API de rethinking: uma API criada nunca termina quebrada
    sem o Art tentar consertá-la pelo menos uma vez.
    """
    limite = _max_reparos()
    historico = []
    atual_codigo, atual_teste, atual_erro = codigo, test_code, erro

    base = {
        'type': 'create_api',
        'name': slug,
        'reparo': 'rethinking_api',
        'historico_reparo': [],
    }
    if limite <= 0:
        base.update({'ok': False, 'tested': False,
                     'detail': f'API "{slug}" salva, mas falhou no autoteste: {str(erro)[:300]}'})
        return base

    sistema = prompts().get('reparo_api', DEFAULT_PROMPTS['reparo_api'])
    for tentativa in range(1, limite + 1):
        decisao = rethinking_api.decidir_continuar(historico, limite, atual_erro)
        if not decisao['continuar']:
            base['motivo_parada'] = decisao['motivo']
            break

        diagnostico = rethinking_api.analisar_erro(atual_erro, atual_codigo, atual_teste)
        briefing = rethinking_api.montar_prompt_correcao(
            slug, atual_codigo, atual_teste, atual_erro, diagnostico, historico)
        try:
            resposta = _ai_chat_robusto(
                [{'role': 'system', 'content': sistema},
                 {'role': 'user', 'content': briefing}],
                max_tokens=2600, permitir_reasoning=True,
            )
        except Exception as e:
            log_exception('reparo_api.ia.' + slug, e)
            historico.append({'tentativa': tentativa, 'erro': 'falha ao pedir a correção: ' + str(e)[:180]})
            break

        correcao = rethinking_api.validar_correcao(resposta)
        if not correcao.get('ok'):
            historico.append({'tentativa': tentativa,
                              'erro': 'correção inutilizável: ' + str(correcao.get('motivo') or '')})
            continue

        novo_codigo = _ensure_api_prompt_in_code(correcao['code'], slug, '')
        novo_teste = correcao.get('test_code') or atual_teste
        if novo_codigo.strip() == (atual_codigo or '').strip():
            historico.append({'tentativa': tentativa, 'erro': 'a IA devolveu o mesmo código'})
            base['motivo_parada'] = 'a correção não mudou o código'
            break

        api_path.write_text(novo_codigo + '\n', encoding='utf-8')
        try:
            _test_api_module(api_path, slug, novo_codigo, novo_teste)
        except Exception as e:
            log_exception('reparo_api.teste.' + slug, e)
            historico.append({'tentativa': tentativa, 'erro': str(e)[:400]})
            atual_codigo, atual_teste, atual_erro = novo_codigo, novo_teste, str(e)
            continue

        base.update({
            'ok': True, 'tested': True, 'reparada': True, 'tentativas': tentativa,
            'explicacao_reparo': correcao.get('explicacao') or '',
            'historico_reparo': historico[-4:],
            'detail': (f'API "{slug}" falhou no primeiro teste, a API de rethinking corrigiu '
                       f'em {tentativa} tentativa(s) e o autoteste passou.'),
        })
        log_event('INFO', 'reparo_api', f'{slug} corrigida em {tentativa} tentativa(s)')
        return base

    base.update({
        'ok': False, 'tested': False, 'reparada': False, 'tentativas': len(historico),
        'historico_reparo': historico[-4:],
        'detail': (f'API "{slug}" continua falhando após {len(historico)} tentativa(s) de reparo. '
                   f'Último erro: {atual_erro[:280]}'),
    })
    log_event('ERROR', 'reparo_api', f'{slug} não passou no autoteste após reparos', atual_erro[:800])
    return base


def _execute_single_action(item, c):
    if not isinstance(item, dict):
        return {'type': 'unknown', 'ok': False, 'detail': 'Ação inválida.'}
    atype = str(item.get('type', '')).strip().lower()

    if atype in ('create_memory', 'update_memory'):
        content = str(item.get('content', '')).strip()[:500]
        if not content:
            return {'type': atype, 'ok': False, 'detail': 'Memória vazia ignorada.'}
        c.execute('INSERT OR IGNORE INTO memories(content,created) VALUES(?,?)', (content, time.time()))
        return {'type': 'create_memory', 'ok': True, 'detail': f'Memória salva: "{content[:90]}"'}

    if atype == 'delete_memory':
        target = str(item.get('content', '')).strip()
        if not target:
            return {'type': atype, 'ok': False, 'detail': 'Texto da memória a remover não informado.'}
        cur = c.execute('DELETE FROM memories WHERE content=?', (target,))
        if cur.rowcount == 0:
            cur = c.execute('DELETE FROM memories WHERE LOWER(content) LIKE ?', (f'%{target.lower()}%',))
        return {'type': 'delete_memory', 'ok': cur.rowcount > 0, 'detail': f'{cur.rowcount} memória(s) removida(s) para "{target[:60]}".'}

    if atype in ('create_skill', 'update_skill'):
        slug = _slugify_name(item.get('name') or item.get('title'))
        if not slug:
            return {'type': atype, 'ok': False, 'detail': 'Nome de skill inválido.'}
        title = str(item.get('title') or slug.replace('_', ' ').title()).strip()
        desc = str(item.get('description') or '').strip()
        body = str(item.get('content') or '').strip()
        apis_ref = [_slugify_name(a) for a in (item.get('apis') or []) if _slugify_name(a)]
        skills_dir = paths.skills_dir()
        skills_dir.mkdir(parents=True, exist_ok=True)
        skill_path = skills_dir / f'{slug}.md'
        parts = [f'# {title}']
        if desc and desc.lower() not in body.lower():
            parts.append(desc)
        missing_refs = [a for a in apis_ref if f'@api:{a}' not in body and a not in body]
        if missing_refs:
            parts.append('APIs relacionadas: ' + ', '.join(f'@api:{a}' for a in missing_refs))
        if body:
            parts.append(body)
        skill_path.write_text('\n'.join(parts).strip() + '\n', encoding='utf-8')
        return {'type': 'create_skill', 'name': slug, 'ok': True, 'detail': f'Skill "{slug}" salva em {paths.caminho_exibicao(skill_path)}'}

    if atype == 'delete_skill':
        slug = _slugify_name(item.get('name') or item.get('title'))
        if not slug:
            return {'type': atype, 'ok': False, 'detail': 'Nome de skill inválido.'}
        skill_path = paths.skills_dir() / f'{slug}.md'
        if skill_path.exists():
            skill_path.unlink()
            return {'type': 'delete_skill', 'name': slug, 'ok': True, 'detail': f'Skill "{slug}" removida.'}
        return {'type': 'delete_skill', 'name': slug, 'ok': False, 'detail': f'Skill "{slug}" não encontrada.'}

    if atype in ('create_api', 'update_api'):
        slug = _slugify_name(item.get('name'))
        reserved = {p[:-3] for p in NATIVE_APIS}
        if not slug or slug in ('__init__',) or slug in reserved:
            return {'type': atype, 'ok': False, 'detail': f'Nome de API reservado ou inválido: "{item.get("name", "")}".'}
        code = str(item.get('code') or '').strip()
        if not code:
            return {'type': atype, 'ok': False, 'detail': f'Código Python vazio para API "{slug}".'}
        desc = str(item.get('description') or '').strip()
        if desc and not code.lstrip().startswith(('#', '"""', "'''")):
            code = f'# {desc}\n' + code
        code = _ensure_api_prompt_in_code(code, slug, desc)
        api_dir = paths.api_dir()
        api_dir.mkdir(parents=True, exist_ok=True)
        api_path = api_dir / f'{slug}.py'
        api_path.write_text(code + '\n', encoding='utf-8')
        test_code = str(item.get('test_code') or '')
        try:
            _test_api_module(api_path, slug, code, test_code)
            return {'type': 'create_api', 'name': slug, 'ok': True, 'tested': True,
                    'detail': f'API "{slug}" salva em {paths.caminho_exibicao(api_path)} e testada com sucesso.'}
        except Exception as e:
            log_exception('actions.test_api.' + slug, e)
            return _reparar_api(slug, api_path, code, test_code, str(e))

    if atype == 'call_api':
        slug = _slugify_name(item.get('name'))
        if not slug or slug == '__init__':
            return {'type': atype, 'ok': False, 'detail': 'Nome de API inválido para execução.'}
        api_path = paths.api_dir() / f'{slug}.py'
        if not api_path.exists():
            return {'type': atype, 'name': slug, 'ok': False, 'detail': f'API "{slug}" não encontrada em data/API.'}
        src = api_path.read_text(encoding='utf-8', errors='ignore')
        funcs = [f['name'] for f in _extract_py_functions(src) if not f['name'].startswith('_')]
        fn_name = str(item.get('function') or (funcs[0] if funcs else '')).strip()
        if not fn_name or fn_name.startswith('_'):
            return {'type': atype, 'name': slug, 'ok': False, 'detail': f'Função inválida na API "{slug}".'}
        try:
            spec = importlib.util.spec_from_file_location(f'art_api_{slug}', str(api_path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except ModuleNotFoundError as e:
            pacote = str(e.name or '').split('.')[0]
            pedido = ferramentas.instalar_pacote(
                pacote, motivo=f'A API "{slug}" depende de "{pacote}".', confirmado=False)
            return {
                'type': atype, 'name': slug, 'ok': False,
                'detail': f'A API "{slug}" precisa da biblioteca "{pacote}", que não está instalada. Pedido de instalação criado.',
                'instalacao_pendente': pedido.get('pedido'),
                'pacote_faltante': pacote,
            }
        fn = getattr(mod, fn_name, None)
        if not callable(fn):
            return {'type': atype, 'name': slug, 'function': fn_name, 'ok': False, 'detail': f'Função "{fn_name}" não encontrada em "{slug}".'}
        raw_args = item.get('args')
        if isinstance(raw_args, dict):
            result = fn(**raw_args)
        elif isinstance(raw_args, list):
            result = fn(*raw_args)
        elif raw_args is None:
            result = fn()
        else:
            result = fn(raw_args)
        try:
            json.dumps(result, ensure_ascii=False)
            serializable = result
        except TypeError:
            serializable = str(result)
        try:
            _auditoria_registrar(
                'API / {}.{}'.format(slug, fn_name),
                'argumentos: ' + (json.dumps(raw_args, ensure_ascii=False)[:700]
                                  if raw_args is not None else '(sem argumentos)'),
                resposta=json.dumps(serializable, ensure_ascii=False)[:3000],
            )
        except Exception:  # noqa: BLE001 - auditoria é opcional
            pass
        return {
            'type': 'call_api',
            'name': slug,
            'function': fn_name,
            'ok': True,
            'result': serializable,
            'detail': f'API "{slug}.{fn_name}" executada com sucesso.',
        }

    if atype == 'delete_api':
        slug = _slugify_name(item.get('name'))
        reserved = {p[:-3] for p in NATIVE_APIS}
        if not slug or slug in reserved:
            return {'type': atype, 'ok': False, 'detail': f'Não é possível remover a API nativa "{slug}".'}
        api_path = paths.api_dir() / f'{slug}.py'
        if api_path.exists():
            api_path.unlink()
            return {'type': 'delete_api', 'name': slug, 'ok': True, 'detail': f'API "{slug}" removida de data/API.'}
        return {'type': 'delete_api', 'name': slug, 'ok': False, 'detail': f'API "{slug}" não encontrada.'}

    # --- Instalações: apenas PEDEM permissão. Nunca instalam sozinhas. -------
    if atype in ('install_python', 'instalar_biblioteca', 'instalar_pacote'):
        pacote = str(item.get('pacote') or item.get('name') or '').strip()
        motivo = str(item.get('motivo') or item.get('reason') or '').strip()
        if not pacote:
            return {'type': atype, 'ok': False, 'detail': 'Informe o nome do pacote Python.'}
        resultado = ferramentas.instalar_pacote(pacote, motivo=motivo)
        return {
            'type': 'install_python', 'ok': False, 'name': pacote,
            'detail': resultado.get('mensagem') or resultado.get('erro') or 'Solicitação criada.',
            'instalacao_pendente': resultado.get('pedido'),
            'status': resultado.get('status'),
        }

    if atype in ('install_program', 'instalar_programa'):
        nome = str(item.get('nome') or item.get('name') or item.get('programa') or '').strip()
        motivo = str(item.get('motivo') or '').strip()
        if not nome:
            return {'type': atype, 'ok': False, 'detail': 'Informe o nome do programa.'}
        resultado = ferramentas.instalar_programa(nome, motivo=motivo)
        return {
            'type': 'install_program', 'ok': False, 'name': nome,
            'detail': resultado.get('mensagem') or resultado.get('erro') or 'Solicitação criada.',
            'instalacao_pendente': resultado.get('pedido'),
            'status': resultado.get('status'),
        }

    if atype in ('install_chromium', 'instalar_chromium'):
        resultado = navegador.preparar()
        return {
            'type': 'install_chromium', 'ok': False,
            'detail': resultado.get('mensagem') or resultado.get('erro') or 'Chromium já está pronto.',
            'instalacao_pendente': resultado.get('pedido'),
            'status': resultado.get('status'),
        }

    return {'type': atype or 'unknown', 'ok': False, 'detail': f'Ação desconhecida: {atype}'}

def _execute_art_actions(raw_answer, c):
    pattern = re.compile(r'<art_actions>\s*(?:```(?:json)?\s*)?([\s\S]*?)(?:\s*```)?\s*</art_actions>', re.I)
    matches = pattern.findall(raw_answer or '')
    clean_answer = pattern.sub('', raw_answer or '').strip()
    if not matches:
        return clean_answer, []
    action_results = []
    for block in matches:
        try:
            parsed = json.loads(block.strip())
        except Exception as e:
            log_exception('actions.parse', e)
            action_results.append({'type': 'parse', 'ok': False, 'detail': f'Falha ao interpretar bloco de ações: {e}'})
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items[:10]:
            try:
                action_results.append(_execute_single_action(item, c))
            except Exception as e:
                log_exception('actions.exec', e)
                action_results.append({'type': str(item.get('type', 'unknown')) if isinstance(item, dict) else 'unknown', 'ok': False, 'detail': str(e)})
    failed = [r['detail'] for r in action_results if not r.get('ok') and r.get('type') != 'install_python' and r.get('type') != 'install_program' and r.get('type') != 'install_chromium']
    pending = [r for r in action_results if r.get('instalacao_pendente')]
    if failed:
        clean_answer = (clean_answer + '\n\n⚠️ ' + ' '.join(failed)).strip()
    if pending:
        nomes = ', '.join(str(r.get('name') or r.get('type')) for r in pending)
        clean_answer = (clean_answer + f'\n\n🔐 Pedi sua permissão para instalar: {nomes}. Confirme no aviso do Art.').strip()
    if not clean_answer and action_results:
        clean_answer = '\n'.join(f'- {r["detail"]}' for r in action_results)
    return clean_answer, action_results

def _match_relevant_skills(user_text, skills):
    text = (user_text or '').lower()
    if not text or not skills:
        return []
    tokens = {t for t in re.findall(r'[a-z0-9_áàâãéêíóôõúç]+', text) if len(t) >= 4}
    scored = []
    for s in skills:
        name = s['name'].lower()
        score = 0
        if name in text or name.replace('_', ' ') in text:
            score += 6
        hay = f"{s.get('title', '')} {s.get('description', '')}".lower()
        for tok in tokens:
            if tok in hay:
                score += 1
        if score >= 2:
            scored.append((score, s))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [s for _, s in scored[:2]]

def _build_chat_messages(c, context='', use_search=False, plano_pensamento=None,
                         conversation_id=None, mencoes_api=None, anexos_texto='',
                         workspace=''):
    if conversation_id:
        history = [dict(x) for x in c.execute(
            'SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 14',
            (conversation_id,))][::-1]
    else:
        history = [dict(x) for x in c.execute('SELECT role,content FROM messages ORDER BY id DESC LIMIT 14')][::-1]
    memories = [x['content'] for x in c.execute('SELECT content FROM memories ORDER BY id DESC LIMIT 20')]
    p_map = prompts()
    last_user_text = next((m['content'] for m in reversed(history) if m['role'] == 'user'), '')
    if context and history and history[-1]['role'] == 'user':
        search_guide = p_map.get('web_search', DEFAULT_PROMPTS['web_search'])
        history[-1]['content'] += f'\n\n{search_guide}\n\n{context}'
    cat = catalog()
    skills_txt = ', '.join(
        f"{s['name']} ({s['description']})" + (f" [APIs: {', '.join(s['linked_apis'])}]" if s.get('linked_apis') else '')
        for s in cat.get('skills', [])
    ) or 'nenhuma'
    apis_by_name = {a['name']: a for a in cat.get('apis', [])}

    matched_skills = _match_relevant_skills(last_user_text, cat.get('skills', []))
    apis_relevantes = []
    for skill in matched_skills:
        for api_name in skill.get('linked_apis', []):
            if api_name not in apis_relevantes:
                apis_relevantes.append(api_name)
    for api in cat.get('apis', []):
        if re.search(r'\b' + re.escape(api['name']) + r'\b', last_user_text, re.I):
            if api['name'] not in apis_relevantes:
                apis_relevantes.insert(0, api['name'])

    # Só as APIs realmente envolvidas recebem as instruções completas; o resto
    # vai em uma linha. Isso mantém o prompt curto e a resposta rápida.
    detalhadas = []
    for nome in list(dict.fromkeys(['files', 'web_search'] + apis_relevantes)):
        if nome in apis_by_name and nome not in detalhadas:
            detalhadas.append(nome)
    detalhadas = detalhadas[:5]

    api_prompt_blocks = []
    for nome in detalhadas:
        a = apis_by_name[nome]
        ap = a.get('api_prompt') or {}
        api_prompt_blocks.append(
            f"### API `{a['name']}` ({a['path']})\n"
            f"- Rascunho: {str(ap.get('rascunho', a['description']))[:400]}\n"
            f"- Como pedir/ativar: {str(ap.get('como_ativar', ''))[:500]}\n"
            f"- Resposta da API: {str(ap.get('formato_resposta', ''))[:400]}\n"
            f"- Como entender a resposta: {str(ap.get('como_interpretar', ''))[:500]}"
        )
    compactas = [a for a in cat.get('apis', []) if a['name'] not in detalhadas]
    if compactas:
        api_prompt_blocks.append(
            '### Outras APIs disponíveis (chame com call_api se precisar)\n'
            + '\n'.join('- `{}`: {}'.format(a['name'], a['description'][:140]) for a in compactas)
        )
    apis_injected_txt = '\n\n'.join(api_prompt_blocks) if api_prompt_blocks else 'Nenhuma API disponível.'
    mem_txt = '\n'.join('- ' + m for m in memories) if memories else '(nenhuma)'
    sys_parts = [p_map.get('system', DEFAULT_PROMPTS['system'])]
    if use_search:
        search_guide = p_map.get('web_search', DEFAULT_PROMPTS['web_search'])
        sys_parts.append(f"[PESQUISA NA WEB ATIVADA]\n{search_guide}")
    # A pesquisa é nativa e automática: o modelo precisa saber interpretar o
    # contexto multi-rodada e não deve pedir um "botão" ao usuário.
    sys_parts.append(p_map.get('autonomia_web', DEFAULT_PROMPTS['autonomia_web']))
    # Autonomia de continuidade: não parar na primeira ideia plausível.
    sys_parts.append(p_map.get('autonomia_continuada', DEFAULT_PROMPTS['autonomia_continuada']))
    # Capacidade de PEDIR instalações (sempre com permissão do usuário).
    sys_parts.append(p_map.get('instalacao_autonoma', DEFAULT_PROMPTS['instalacao_autonoma']))
    if anexos_texto:
        sys_parts.append(p_map.get('anexos', DEFAULT_PROMPTS['anexos']))
    if workspace:
        sys_parts.append(p_map.get('workspace', DEFAULT_PROMPTS['workspace']))
        sys_parts.append(
            'WORKSPACE ATIVO desta conversa: `{}`.\n'
            'Você pode criar, ler, editar, mover, copiar e apagar arquivos e pastas '
            'dentro dessa pasta usando a API `workspace` via call_api (listar, ler, '
            'extrair, escrever, anexar, criar_pasta, mover, copiar, apagar, buscar). '
            'Os caminhos são relativos à raiz do Workspace. Antes de mexer em algo '
            'que já existe, liste/leia para não sobrescrever conteúdo importante.'
            .format(workspace))
    if mencoes_api:
        sys_parts.append(p_map.get('apis_mencionadas', DEFAULT_PROMPTS['apis_mencionadas']))
        sys_parts.append(
            'APIs que o usuário pediu explicitamente com "@" nesta mensagem: '
            + ', '.join('@' + str(nome) for nome in mencoes_api)
            + '.\nOs resultados reais (ou o motivo de não acionar) já estão no contexto. '
              'NÃO emita call_api de novo para essas APIs: interprete o resultado recebido.')
    # Instruções da interface rica (<art_ui>): botões e modais na resposta.
    sys_parts.append(p_map.get('interface', DEFAULT_PROMPTS['interface']))
    actions_prompt = p_map.get('actions', DEFAULT_PROMPTS['actions'])
    if actions_prompt:
        sys_parts.append(actions_prompt)
    sys_parts.append(f"APIs auto-injetadas (instruções próprias de cada API):\n\n{apis_injected_txt}")
    sys_parts.append(f'Catálogo atual:\n- Skills: {skills_txt}\n\nMemórias relevantes:\n{mem_txt}')

    if plano_pensamento:
        guia = p_map.get('thinking', DEFAULT_PROMPTS['thinking'])
        sys_parts.append(f"{guia}\n\n{pensador.resumo_prompt(plano_pensamento)}")

    matched_skills = _match_relevant_skills(last_user_text, cat.get('skills', []))
    if matched_skills:
        skill_blocks = []
        referenced_api_names = []
        for s in matched_skills:
            skill_blocks.append(f"### Skill: {s['name']}\n{s['content'][:3200]}")
            for api_name in s.get('linked_apis', []):
                if api_name in apis_by_name and api_name not in referenced_api_names:
                    referenced_api_names.append(api_name)
        if referenced_api_names:
            api_notes = []
            for api_name in referenced_api_names[:4]:
                api_info = apis_by_name[api_name]
                fns = ', '.join(f['signature'] for f in api_info.get('functions', [])[:5])
                api_notes.append(f"- {api_info['path']}: {api_info['description']}" + (f" | Funções: {fns}" if fns else ''))
            skill_blocks.append("### APIs referenciadas pelas skills\n" + '\n'.join(api_notes))
        sys_parts.append("Instruções das skills relevantes para este pedido:\n\n" + '\n\n'.join(skill_blocks))

    return [{'role': 'system', 'content': '\n\n'.join(sys_parts)}] + history

def _save_assistant_reply(c, answer, context='', raw_sources=None, action_results=None,
                          thoughts=None, thinking=None, conversation_id=None, ui=None,
                          recursos=None, pesquisa=None, anexos=None, workspace=''):
    cur = c.execute('INSERT INTO messages(role,content,created,conversation_id) VALUES(?,?,?,?)',
                    ('assistant', answer, time.time(), conversation_id))
    message_id = cur.lastrowid
    sources = _sanitize_sources(raw_sources)
    actions = action_results or []
    parts = []
    if actions:
        ok_count = sum(1 for a in actions if a.get('ok'))
        parts.append(f'{ok_count}/{len(actions)} ação(ões) interna(s) executada(s).')
    if sources:
        parts.append(f'Pesquisei e consultei {len(sources)} página(s).')
    elif context:
        parts.append('Usei o contexto de pesquisa fornecido junto com sua pergunta.')
    if not parts:
        parts.append('Considerei seu pedido, as mensagens recentes, as instruções e as memórias disponíveis.')
    thought_steps = list(thoughts or [])
    if not thought_steps:
        thought_steps.append('Analisei o pedido usando o histórico recente, memórias e APIs disponíveis.')
    if actions:
        thought_steps.append(f'Executei {len(actions)} ação(ões) interna(s) solicitada(s).')
    if sources:
        thought_steps.append(f'Consultei {len(sources)} página(s) da web como fonte.')
    if anexos:
        thought_steps.append(f'Li {len(anexos)} documento(s) anexado(s) pelo usuário.')
    if workspace:
        thought_steps.append(f'Usei o Workspace da conversa: {workspace}.')
    meta = {'summary': ' '.join(parts), 'sources': sources, 'actions': actions,
            'thoughts': thought_steps, 'recursos': recursos or {},
            'pesquisa': pesquisa or {}}
    if anexos:
        meta['anexos'] = anexos
    if workspace:
        meta['workspace'] = workspace
    if ui:
        meta['ui'] = ui
    if thinking:
        meta['thinking'] = thinking
        meta['thoughts'] = list(thoughts or []) or thought_steps
    c.execute('INSERT INTO message_meta(message_id,meta) VALUES(?,?)',
              (message_id, json.dumps(meta, ensure_ascii=False)))
    return message_id, meta

def _resolve_api_calls_with_ai(raw_answer, chat_messages, c):
    answer, action_results = _execute_art_actions(raw_answer, c)
    call_results = [r for r in action_results if r.get('type') == 'call_api']
    extra_sources = []
    for cr in call_results:
        if cr.get('name') == 'web_search' and isinstance(cr.get('result'), list):
            extra_sources.extend(cr['result'])
    if not call_results:
        return answer, action_results, extra_sources

    apis_by_name = {a['name']: a for a in catalog().get('apis', [])}
    lines = []
    for cr in call_results:
        api_info = apis_by_name.get(cr.get('name'), {})
        guide = (api_info.get('api_prompt') or {}).get('como_interpretar', '')
        payload_str = json.dumps(cr.get('result'), ensure_ascii=False)[:12000] if cr.get('ok') else cr.get('detail', '')
        lines.append(
            f"- API `{cr.get('name')}.{cr.get('function', '')}` ({'ok' if cr.get('ok') else 'erro'}): {payload_str}"
            + (f"\n  Como interpretar: {guide}" if guide else '')
        )
    followup_messages = chat_messages + [
        {'role': 'assistant', 'content': raw_answer},
        {'role': 'user', 'content': 'Resultados reais das APIs acionadas:\n' + '\n'.join(lines) + '\n\nCom base nesses retornos reais e nas instruções de interpretação acima, responda ao usuário de forma clara sem reemitir call_api.'},
    ]
    _auditoria_rotulo('interpretação de APIs')
    interpreted = _ai_chat_robusto(followup_messages)
    pattern = re.compile(r'<art_actions>[\s\S]*?</art_actions>', re.I)
    clean_interpreted = pattern.sub('', interpreted or '').strip()
    return clean_interpreted or answer, action_results, extra_sources

# ---------------------------------------------------------------------------
# Pipeline de raciocínio (pensar -> repensar -> responder)
# ---------------------------------------------------------------------------

class _Cancelado(Exception):
    pass

def _pesquisa_automatica_ligada():
    return flag(config(), 'pesquisa_auto', '1')

def _rascunho_permitido():
    return flag(config(), 'rascunho', '1')

def _navegador_permitido():
    return flag(config(), 'usar_navegador', '1')

def bandeja_ligada():
    """Minimizar para os ícones ocultos (bandeja do sistema)."""
    return flag(config(), 'bandeja', '1')

def voz_idioma():
    return (_texto_app('voz_idioma', 'pt-BR') or 'pt-BR').strip()

def voz_segundos():
    try:
        return max(4, min(60, int(_texto_app('voz_segundos', '12') or 12)))
    except ValueError:
        return 12

def _modo_esforco():
    return config().get('app', 'esforco', fallback='auto').strip().lower() or 'auto'

def _gerar_resposta(user_msg, display_message, context, raw_sources, use_search, search_query,
                    passo=None, ao_navegar=None, conversation_id=None, ao_progresso=None,
                    anexos_ids=None):
    """Pipeline: esforço -> pesquisa autônoma -> (repensar) -> resposta -> interface."""
    def marcar(texto):
        if passo:
            passo(texto)

    passadas = [0]

    def contar_passada():
        passadas[0] += 1

    inicio = time.time()
    _auditoria_iniciar()
    c = db()
    try:
        conversa = _resolver_conversa(c, conversation_id)
        conversation_id = conversa['id']
        modo_conversa = conversa.get('effort_mode') or 'auto'
        nivel_forcado = esforco_cognitivo.nivel_manual(modo_conversa)
        historico = [dict(x) for x in c.execute(
            'SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 8',
            (conversation_id,))][::-1]
    finally:
        c.close()

    # Workspace e anexos ficam ligados à conversa desta execução.
    workspace_ativo = ''
    try:
        workspace_ativo = _workspace_contexto(conversa)
    except Exception as e:  # noqa: BLE001
        log_exception('workspace.contexto', e)
    anexos_metas = []
    anexos_texto = ''
    if anexos_ids:
        try:
            from backend import anexos
            bloco_anexos = anexos.texto_para_prompt(list(anexos_ids))
            anexos_metas = bloco_anexos.get('metas') or []
            if bloco_anexos.get('texto'):
                anexos_texto = bloco_anexos['texto']
                context = ('[DOCUMENTOS ANEXADOS PELO USUÁRIO — conteúdo real]\n'
                           + anexos_texto + ('\n\n' + context if context else ''))
                marcar('Lendo {} documento(s) anexado(s)...'.format(len(anexos_metas)))
        except Exception as e:  # noqa: BLE001
            log_exception('chat.anexos', e)

    p_map = prompts()
    modo_global = _modo_esforco()
    if nivel_forcado is None and modo_global != 'auto':
        nivel_forcado = esforco_cognitivo.nivel_manual(modo_global)
    plano = pensador.planejar(user_msg, historico, modo=modo_global, nivel_forcado=nivel_forcado)
    orcamento = dict(plano.get('orcamento') or {})
    marcar('Esforço {}/5{} · {}'.format(
        plano['nivel'], ' (fixo)' if plano.get('manual') else '', plano['profundidade']))

    # A pesquisa é decidida pelo próprio programa (nunca por um botão): termos do
    # pedido, intenção sensível ao tempo e o nível de esforço a habilitam.
    texto_pedido = (user_msg or '').lower()
    quer_pesquisa = bool(re.search(
        r'\b(pesquis\w*|busc\w*|procur\w*|consulte|internet|web|google|not[íi]cia)', texto_pedido))
    precisa_pesquisa = bool(use_search) or bool(plano['usar_pesquisa']) or quer_pesquisa
    if precisa_pesquisa and not quer_pesquisa and not use_search and not _pesquisa_automatica_ligada():
        precisa_pesquisa = False

    consulta = (search_query or user_msg or '').strip()
    pesquisa_info = None
    rodadas_pesquisa = []
    reavaliacoes = []
    interacoes = []
    capturas = []
    atividade_navegador = {'quadros': [], 'ativo': False, 'consulta': consulta, 'paginas': 0}
    contexto_pesquisa = ''
    fontes_coletadas = []
    mencoes_api = _extrair_mencoes_api(display_message or user_msg)
    acionamentos = []

    def _publicar_progresso(extra=None):
        if not ao_progresso:
            return
        dados = {
            'consulta': consulta,
            'rodadas': int((pesquisa_info or {}).get('rodadas') or len(rodadas_pesquisa)),
            'paginas': int((pesquisa_info or {}).get('paginas') or 0),
            'fontes': len(fontes_coletadas),
            'confianca': (pesquisa_info or {}).get('confianca') or '',
        }
        dados.update(extra or {})
        try:
            ao_progresso(dados)
        except Exception:  # noqa: BLE001 - progresso é opcional
            pass

    # APIs pedidas explicitamente com "@nome": o programa decide (com a IA) se
    # faz sentido e executa ele mesmo, para a menção nunca ser ignorada.
    if mencoes_api:
        marcar('Acionando API(s) pedida(s): ' + ', '.join('@' + m for m in mencoes_api))
        catalogo_apis = _apis_por_nome()
        for nome_api in mencoes_api:
            info_api = catalogo_apis.get(nome_api)
            if not info_api:
                acionamentos.append({'api': nome_api, 'acionada': False,
                                     'motivo': 'API não encontrada no catálogo'})
                _auditoria_registrar('API mencionada / ' + nome_api,
                                     'menção no texto do usuário',
                                     erro='API não encontrada no catálogo local')
                continue
            decisao = _decidir_acionamento_api(info_api, display_message, historico)
            contar_passada()
            if decisao is None:
                acionamentos.append({'api': nome_api, 'acionada': False,
                                     'motivo': 'não foi possível decidir o acionamento agora'})
                continue
            if decisao['acionar']:
                resultado_api = _executar_api_direta(
                    nome_api, decisao['function'], decisao['args'])
                ok_api = bool(resultado_api.get('ok'))
                acionamentos.append({
                    'api': nome_api,
                    'acionada': True,
                    'function': decisao['function'],
                    'args': decisao['args'],
                    'resultado': resultado_api.get('result') if ok_api else None,
                    'erro': '' if ok_api else str(resultado_api.get('detail') or ''),
                    'motivo': decisao['motivo'],
                })
                _auditoria_registrar(
                    'API mencionada / {}.{}'.format(nome_api, decisao['function']),
                    json.dumps({'args': decisao['args'], 'motivo': decisao['motivo']},
                               ensure_ascii=False)[:1200],
                    resposta=json.dumps(resultado_api.get('result'), ensure_ascii=False)[:3000] if ok_api else '',
                    erro='' if ok_api else str(resultado_api.get('detail') or '')[:500],
                )
                marcar('API {} {}'.format(nome_api, 'acionada' if ok_api else 'falhou'))
            else:
                acionamentos.append({'api': nome_api, 'acionada': False,
                                     'motivo': decisao['motivo'] or 'não fazia sentido no contexto'})
                _auditoria_registrar('API mencionada / ' + nome_api,
                                     'decisão: NÃO acionar', resposta=decisao['motivo'])
                marcar('API {} não acionada: {}'.format(
                    nome_api, (decisao['motivo'] or 'não fazia sentido')[:120]))
        if acionamentos:
            bloco_apis = _bloco_resultados_apis(acionamentos)
            context = (bloco_apis + ('\n\n' + context if context else '')).strip()

    if precisa_pesquisa:
        marcar('Pesquisando na web (até {} rodada(s))...'.format(
            orcamento.get('rodadas_pesquisa', 1)))
        if ao_navegar and _navegador_permitido():
            try:
                ao_navegar(atividade_navegador)
            except Exception:  # noqa: BLE001
                pass
        def _consultas_com_contagem(consulta_base, resumo, lacunas):
            """Só gasta uma requisição quando a pesquisa realmente precisa de novas consultas."""
            contar_passada()
            return _gerar_consultas_ia(consulta_base, resumo, lacunas)

        gerar_consultas = _consultas_com_contagem if plano['nivel'] >= 3 else None
        try:
            pacote = _normalizar_pacote_pesquisa(_pesquisar_autonomo(
                consulta, nivel=plano['nivel'], historico=historico,
                gerar_consultas=gerar_consultas,
                permitir_interacao=_navegador_permitido(),
                atividade=atividade_navegador, ao_capturar=ao_navegar,
                ao_progresso=_publicar_progresso))
            rodadas_pesquisa = list(pacote.get('rodadas') or [])
            fontes_coletadas = list(pacote.get('fontes') or [])
            contexto_pesquisa = pacote.get('contexto') or ''
            interacoes = list(pacote.get('interacoes') or [])
            capturas = list(pacote.get('capturas') or [])
            if capturas:
                atividade_navegador['quadros'] = (atividade_navegador.get('quadros') or []) + capturas
            marcar('Pesquisa: {} fonte(s) em {} rodada(s)'.format(
                len(fontes_coletadas), pacote.get('total_rodadas') or len(rodadas_pesquisa) or 1))
            pesquisa_info = {
                'total_fontes': len(fontes_coletadas),
                'rodadas': int(pacote.get('total_rodadas') or len(rodadas_pesquisa) or 1),
                'paginas': int(pacote.get('paginas') or 0),
                'buscas': int(pacote.get('buscas') or 0),
                'confianca': pacote.get('confianca') or 'baixa',
                'lacunas': pacote.get('lacunas') or [],
                'interacoes': len(interacoes),
                'fontes': [
                    {'title': str(f.get('title') or f.get('titulo') or f.get('url') or '')[:200],
                     'url': str(f.get('url') or '')}
                    for f in fontes_coletadas[:20]
                    if str(f.get('url') or '').startswith(('http://', 'https://'))
                ],
                'diagnostico': pacote.get('diagnostico') or {},
            }
            if fontes_coletadas:
                raw_sources = fontes_coletadas
            _auditoria_registrar(
                'pesquisa autônoma', consulta,
                '{} fonte(s) em {} rodada(s); confiança {}; lacunas: {}'.format(
                    len(fontes_coletadas),
                    pacote.get('total_rodadas') or len(rodadas_pesquisa) or 1,
                    pacote.get('confianca') or 'baixa',
                    ', '.join(pesquisa_info.get('lacunas') or []) or 'nenhuma'),
                segundos=pacote.get('segundos'))
            if interacoes or capturas:
                _auditoria_registrar(
                    'Chromium / OCR',
                    '{} página(s) exigiram interação; {} captura(s)'.format(
                        len(interacoes), len(capturas)),
                    resposta=json.dumps(interacoes, ensure_ascii=False)[:2500])
            # Autoavaliação no MEIO da requisição: se o que foi lido não cobre o
            # pedido, o esforço sobe e uma segunda rodada de pesquisa acontece.
            ajuste = pensador.reavaliar(plano, {
                'fontes': len(fontes_coletadas),
                'lacunas': pesquisa_info['lacunas'],
                'confianca': pesquisa_info['confianca'],
            })
            reavaliacoes.append(ajuste)
            if ajuste.get('continuar_pesquisa') and int(ajuste.get('nivel') or 0) > int(plano['nivel']):
                novo_nivel = int(ajuste['nivel'])
                marcar('Autoavaliação: subindo o esforço para nível {}/5 e pesquisando de novo...'.format(novo_nivel))
                plano['nivel'] = novo_nivel
                plano['profundidade'] = 'profunda' if novo_nivel >= 4 else plano['profundidade']
                plano['orcamento'] = ajuste.get('orcamento') or orcamento
                plano['esforco']['nivel'] = novo_nivel
                orcamento = dict(plano['orcamento'])
                extras = _consultas_de_lacunas(consulta, pesquisa_info['lacunas'], fontes_coletadas)
                if extras:
                    try:
                        pacote2 = _normalizar_pacote_pesquisa(_pesquisar_autonomo(
                            ' '.join(extras)[:300], nivel=novo_nivel, historico=historico,
                            gerar_consultas=_gerar_consultas_ia,
                            permitir_interacao=_navegador_permitido(),
                            atividade=atividade_navegador, ao_capturar=ao_navegar,
                            ao_progresso=_publicar_progresso))
                        contar_passada()
                        rodadas_pesquisa += list(pacote2.get('rodadas') or [])
                        vistas = {str(f.get('url')) for f in fontes_coletadas}
                        for fonte in pacote2.get('fontes') or []:
                            url = str(fonte.get('url'))
                            if url and url not in vistas:
                                vistas.add(url)
                                fontes_coletadas.append(fonte)
                        if pacote2.get('contexto'):
                            contexto_pesquisa += '\n\n' + str(pacote2['contexto'])
                        pesquisa_info['total_fontes'] = len(fontes_coletadas)
                        pesquisa_info['rodadas'] = int(pesquisa_info['rodadas']) + int(
                            pacote2.get('total_rodadas') or 1)
                        pesquisa_info['lacunas'] = pacote2.get('lacunas') or pesquisa_info['lacunas']
                        if fontes_coletadas:
                            raw_sources = fontes_coletadas
                        marcar('Segunda rodada: {} fonte(s) no total'.format(len(fontes_coletadas)))
                        _auditoria_registrar(
                            'pesquisa autônoma (reavaliação)', ' '.join(extras)[:240],
                            '{} fonte(s) no total; {}'.format(
                                len(fontes_coletadas),
                                pacote2.get('status') or 'ok'),
                            segundos=pacote2.get('segundos'))
                    except Exception as e:  # noqa: BLE001
                        log_exception('chat.pesquisa.extra', e)
            if contexto_pesquisa:
                context = contexto_pesquisa
        except Exception as e:
            log_exception('chat.pesquisa', e)
            marcar('Pesquisa falhou: sigo com o que sei.')
        _publicar_progresso({'ativo': False})

    c = db()
    try:
        chat_messages = _build_chat_messages(
            c, context, use_search=bool(pesquisa_info) or use_search,
            plano_pensamento=plano, conversation_id=conversation_id,
            mencoes_api=mencoes_api, anexos_texto=anexos_texto,
            workspace=workspace_ativo)
    finally:
        c.close()

    rascunho = ''
    auditoria_rascunho = None
    comparacao = None
    erro_rascunho = ''

    quer_rascunho = bool(plano['usar_rascunho']) and _rascunho_permitido()
    if quer_rascunho:
        marcar('Rascunhando o raciocínio...')
        try:
            msgs_rascunho = list(chat_messages) + [
                {'role': 'user', 'content': pensador.instrucao_rascunho(
                    display_message, plano, context, template=p_map.get('rascunho', ''))},
            ]
            _auditoria_rotulo('rascunho interno')
            rascunho = (_ai_chat_robusto(
                msgs_rascunho, max_tokens=2400, permitir_reasoning=True) or '').strip()
            contar_passada()
        except Exception as e:
            log_exception('chat.rascunho', e)
            erro_rascunho = str(e)[:200]
            rascunho = ''
        if rascunho:
            auditoria_rascunho = pensador.auditar(rascunho, display_message)
            marcar('Auditoria do rascunho: rigor {}/100'.format(auditoria_rascunho['pontuacao_rigor']))

    if rascunho:
        # O rascunho é aproveitado: vira a base da resposta final, corrigido
        # pela auditoria quando ela apontou problemas.
        if auditoria_rascunho and auditoria_rascunho['veredito'] != 'pronto_para_responder':
            marcar('Repensando com a auditoria...')
            instrucao = pensador.instrucao_reescrita(
                auditoria_rascunho, display_message, template=p_map.get('reescrita', ''))
            instrucao += '\n\nAgora entregue a RESPOSTA FINAL ao usuário, já corrigida.'
        else:
            marcar('Escrevendo a resposta final...')
            instrucao = p_map.get('resposta_final', DEFAULT_PROMPTS['resposta_final'])
        msgs_final = list(chat_messages) + [
            {'role': 'assistant', 'content': rascunho},
            {'role': 'user', 'content': instrucao},
        ]
        _auditoria_rotulo('repensar e reescrever' if 'repensar' in instrucao.lower() else 'resposta final')
        raw_answer = _ai_chat_robusto(msgs_final)
        contar_passada()
    else:
        marcar('Escrevendo a resposta...')
        _auditoria_rotulo('resposta')
        raw_answer = _ai_chat_robusto(chat_messages)
        contar_passada()

    answer = ''
    action_results = []
    ui = {}
    auditoria_final = None
    recursos = _recursos_vazios()
    message_id = None
    meta = {}
    ciclos_autonomia = []
    c = db()
    try:
        answer, action_results, extra_sources = _resolve_api_calls_with_ai(raw_answer, chat_messages, c)
        # Menções "@api" são registradas como ações internas, mesmo quando a
        # decisão foi não acionar (para a interface mostrar o motivo).
        resultados_mencoes = []
        for item_acao in acionamentos:
            if item_acao.get('acionada'):
                resultados_mencoes.append({
                    'type': 'call_api',
                    'name': item_acao.get('api'),
                    'function': item_acao.get('function'),
                    'ok': not bool(item_acao.get('erro')),
                    'result': item_acao.get('resultado'),
                    'detail': ('API @{}.{} acionada e devolveu resultado.'.format(
                        item_acao.get('api'), item_acao.get('function'))
                        if not item_acao.get('erro') else
                        'API @{}.{} falhou: {}'.format(item_acao.get('api'),
                                                       item_acao.get('function'),
                                                       str(item_acao.get('erro'))[:300])),
                })
            else:
                resultados_mencoes.append({
                    'type': 'call_api',
                    'name': item_acao.get('api'),
                    'ok': False,
                    'detail': 'API @{} não acionada: {}'.format(
                        item_acao.get('api'),
                        str(item_acao.get('motivo') or 'não fazia sentido no contexto')[:300]),
                })
        if resultados_mencoes:
            action_results = resultados_mencoes + list(action_results)
        if re.search(r'"type"\s*:\s*"call_api"', raw_answer or ''):
            contar_passada()
        if extra_sources:
            raw_sources = (list(raw_sources or []) + extra_sources)[:8]
        answer, ui = _extrair_art_ui(answer)
        auditoria_final = pensador.auditar(answer, display_message) if plano['usar_rethinking'] else None
        if rascunho and auditoria_final:
            comparacao = raciocinio_estruturado.comparar_auditorias(auditoria_rascunho, auditoria_final)
            marcar('Auditoria final: rigor {}/100'.format(auditoria_final['pontuacao_rigor']))

        # Autoavaliação final: se a auditoria ainda vê fragilidade e o esforço é
        # automático, o Art sobe o cuidado e revisa antes de entregar.
        if (auditoria_final and not plano.get('manual') and plano['nivel'] >= 3
                and int(auditoria_final.get('pontuacao_rigor') or 100) < 55 and plano['nivel'] < 5):
            marcar('Auditoria apontou fragilidade: revisando com mais cuidado...')
            reavaliacoes.append({
                'nivel': min(5, plano['nivel'] + 1),
                'nivel_anterior': plano['nivel'],
                'mudou': True,
                'motivos': ['auditoria final com rigor baixo'],
            })
            plano['nivel'] = min(5, plano['nivel'] + 1)
            try:
                instrucao_refino = pensador.instrucao_reescrita(
                    auditoria_final, display_message, template=p_map.get('reescrita', ''))
                msgs_refino = list(chat_messages) + [
                    {'role': 'assistant', 'content': answer},
                    {'role': 'user', 'content': instrucao_refino +
                     '\n\nEntregue agora a RESPOSTA FINAL revisada, sem narrar o processo.'},
                ]
                _auditoria_rotulo('refino pós-auditoria')
                revisada = _ai_chat_robusto(msgs_refino)
                contar_passada()
                if revisada and revisada.strip():
                    revisada = re.sub(r'<art_actions>[\s\S]*?</art_actions>', '', revisada, flags=re.I)
                    answer, ui2 = _extrair_art_ui(revisada.strip())
                    if ui2:
                        ui = ui2
                    auditoria_final = pensador.auditar(answer, display_message) or auditoria_final
                    marcar('Resposta revisada (rigor {}/100)'.format(
                        int(auditoria_final.get('pontuacao_rigor') or 0)))
            except Exception as e:  # noqa: BLE001
                log_exception('chat.refino', e)

        # ------------------------------------------------------------------
        # Autonomia persistente. No nível 5 o Art NÃO encerra na primeira
        # resposta: ele verifica se o pedido foi realmente solucionado, descobre
        # o que falta, pesquisa de novo e refaz a resposta. No modo automático
        # ele para quando o esforço deixa de ser 5 (a verificação sugere menos);
        # no modo fixo ele insiste até resolver, com teto de tempo/ciclos para
        # nunca virar um laço infinito.
        # ------------------------------------------------------------------
        max_ciclos = int(orcamento.get('ciclos_autonomia') or 0)
        teto_autonomia = float(orcamento.get('segundos_autonomia') or 0)
        falta_anterior = ''
        sem_progresso = 0
        motivo_fim = ''
        while max_ciclos > 0 and len(ciclos_autonomia) < max_ciclos:
            if teto_autonomia and (time.time() - inicio) >= teto_autonomia:
                motivo_fim = 'teto de tempo do esforço'
                marcar('Autonomia: teto de tempo atingido; entregando o melhor resultado.')
                break
            marcar('Verificando se o pedido foi realmente solucionado...')
            veredito = _verificar_solucao(
                display_message, answer, context or contexto_pesquisa, plano)
            contar_passada()
            if not veredito:
                motivo_fim = 'verificação indisponível'
                break
            ciclo = {
                'numero': len(ciclos_autonomia) + 1,
                'nivel': int(plano['nivel']),
                'solucionado': bool(veredito['solucionado']),
                'certeza': veredito['certeza'],
                'falta': veredito['falta'][:400],
                'esforco_sugerido': veredito['esforco'],
                'motivo': veredito['motivo'][:300],
            }
            ciclos_autonomia.append(ciclo)
            if veredito['solucionado']:
                motivo_fim = 'pedido solucionado'
                marcar('Autonomia: pedido solucionado (certeza {}%).'.format(veredito['certeza']))
                break
            # Modo automático: se o esforço deixou de ser 5, o ciclo encerra
            # (é exatamente a regra "pare quando o esforço deixar de ser 5").
            if (not plano.get('manual') and int(plano['nivel']) >= 5
                    and int(veredito['esforco']) < 5):
                novo_nivel = max(1, min(5, int(veredito['esforco'])))
                reavaliacoes.append({
                    'nivel': novo_nivel, 'nivel_anterior': plano['nivel'], 'mudou': True,
                    'motivos': ['verificação sugeriu esforço {}/5: {}'.format(
                        novo_nivel, (veredito['motivo'] or 'objetivo já atendido')[:200])]})
                plano['nivel'] = novo_nivel
                plano['esforco']['nivel'] = novo_nivel
                motivo_fim = 'esforço reavaliado para {}/5'.format(novo_nivel)
                marcar('Autonomia: esforço reavaliado para {}/5; encerrando sem insistir.'.format(
                    novo_nivel))
                break
            falta = str(veredito['falta'] or '').strip()
            if falta and falta.lower() == falta_anterior.lower():
                sem_progresso += 1
            else:
                sem_progresso = 0
            falta_anterior = falta
            if sem_progresso >= 2 and not veredito.get('consulta'):
                motivo_fim = 'sem progresso novo em duas verificações'
                marcar('Autonomia: sem progresso novo; entregando o que há.')
                break
            # Pesquisa dirigida exatamente ao que a verificação apontou.
            consulta_extra = (veredito.get('consulta') or falta).strip()[:220]
            if consulta_extra and len(consulta_extra) > 8 and _pesquisa_automatica_ligada():
                marcar('Autonomia: pesquisando o que falta...')
                _auditoria_rotulo('pesquisa dirigida')
                try:
                    pacote3 = _normalizar_pacote_pesquisa(_pesquisar_autonomo(
                        consulta_extra, nivel=int(plano['nivel']), historico=historico,
                        permitir_interacao=_navegador_permitido(),
                        atividade=atividade_navegador, ao_capturar=ao_navegar,
                        ao_progresso=_publicar_progresso))
                    novas = 0
                    vistas_auto = {str(f.get('url')) for f in fontes_coletadas}
                    for fonte in pacote3.get('fontes') or []:
                        url_fonte = str(fonte.get('url'))
                        if url_fonte and url_fonte not in vistas_auto:
                            vistas_auto.add(url_fonte)
                            fontes_coletadas.append(fonte)
                            novas += 1
                    rodadas_pesquisa.extend(pacote3.get('rodadas') or [])
                    if novas:
                        contexto_pesquisa = (contexto_pesquisa + '\n\n' +
                                             str(pacote3.get('contexto') or '')).strip()
                        context = contexto_pesquisa or context
                        if pesquisa_info is not None:
                            pesquisa_info['total_fontes'] = len(fontes_coletadas)
                            pesquisa_info['rodadas'] = int(pesquisa_info.get('rodadas') or 0) + int(
                                pacote3.get('total_rodadas') or 1)
                            pesquisa_info['lacunas'] = pacote3.get('lacunas') or pesquisa_info.get(
                                'lacunas') or []
                            pesquisa_info['paginas'] = int(pesquisa_info.get('paginas') or 0) + int(
                                pacote3.get('paginas') or 0)
                        raw_sources = fontes_coletadas
                    _auditoria_registrar(
                        'pesquisa dirigida (autonomia)', consulta_extra,
                        '{} fonte(s) nova(s); {} no total'.format(novas, len(fontes_coletadas)),
                        segundos=pacote3.get('segundos'))
                    marcar('Autonomia: +{} fonte(s) (total {}).'.format(novas, len(fontes_coletadas)))
                except Exception as e:  # noqa: BLE001
                    log_exception('chat.autonomia.pesquisa', e)
            # Refeitura da resposta com o contexto atualizado.
            marcar('Autonomia: aprofundando a resposta...')
            try:
                chat_messages = _build_chat_messages(
                    c, context, use_search=bool(pesquisa_info),
                    plano_pensamento=plano, conversation_id=conversation_id,
                    mencoes_api=mencoes_api, anexos_texto=anexos_texto,
                    workspace=workspace_ativo)
            except Exception as e:  # noqa: BLE001
                log_exception('chat.autonomia.contexto', e)
            instrucao_auto = (p_map.get('continuar_autonomia',
                                        DEFAULT_PROMPTS['continuar_autonomia'])
                              .replace('{falta}', falta or 'revisar e completar a resposta'))
            _auditoria_rotulo('continuação autônoma')
            try:
                nova_resposta = _ai_chat_robusto(
                    list(chat_messages) + [
                        {'role': 'assistant', 'content': answer},
                        {'role': 'user', 'content': instrucao_auto},
                    ])
                contar_passada()
            except Exception as e:  # noqa: BLE001
                log_exception('chat.autonomia.resposta', e)
                motivo_fim = 'falha ao continuar a resposta'
                break
            if not nova_resposta or not nova_resposta.strip():
                motivo_fim = 'resposta vazia na continuação'
                break
            try:
                nova_resposta, novos_resultados, extras = _resolve_api_calls_with_ai(
                    nova_resposta, chat_messages, c)
                if extras:
                    raw_sources = (list(raw_sources or []) + extras)[:10]
            except Exception as e:  # noqa: BLE001
                log_exception('chat.autonomia.acoes', e)
                novos_resultados = []
            nova_resposta, ui_auto = _extrair_art_ui(nova_resposta)
            if nova_resposta.strip():
                answer = nova_resposta.strip()
            if novos_resultados:
                action_results.extend(novos_resultados)
            if ui_auto:
                ui = ui_auto
            if plano['usar_rethinking']:
                auditoria_final = pensador.auditar(answer, display_message) or auditoria_final
            marcar('Autonomia: ciclo {} concluído (rigor {}).'.format(
                len(ciclos_autonomia), (auditoria_final or {}).get('pontuacao_rigor', '?')))
        if ciclos_autonomia:
            marcar('Autonomia: {} ciclo(s) de continuidade.'.format(len(ciclos_autonomia)))

        recursos = _montar_recursos(pesquisa_info, action_results, rodadas_pesquisa,
                                    passadas[0], capturas, interacoes, time.time() - inicio)
        meta_pensamento = pensador.montar_meta(
            plano,
            auditoria_final=auditoria_final,
            rascunho=rascunho,
            auditoria_rascunho=auditoria_rascunho,
            comparacao=comparacao,
            pesquisa=pesquisa_info,
            erro_rascunho=erro_rascunho,
            navegador=atividade_navegador,
            pesquisa_rodadas=rodadas_pesquisa,
            orcamento=orcamento,
            reavaliacoes=reavaliacoes,
            passadas_ia=passadas[0],
            recursos=recursos,
            requisicoes=_auditoria_coletar(),
            autonomia=ciclos_autonomia,
        )
        message_id, meta = _save_assistant_reply(
            c, answer, context, raw_sources, action_results,
            thoughts=meta_pensamento['thoughts'],
            thinking=meta_pensamento['thinking'],
            conversation_id=conversation_id,
            ui=ui,
            recursos=recursos,
            pesquisa=pesquisa_info,
            anexos=anexos_metas,
            workspace=workspace_ativo,
        )
        tocar_conversa(c, conversation_id, nivel=plano['nivel'])
        c.commit()
    finally:
        c.close()
        try:
            from backend import workspace_context
            workspace_context.limpar()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=update_memories_async, args=(display_message + '\n' + answer,), daemon=True).start()
    return {
        'answer': answer,
        'meta': meta,
        'message_id': message_id,
        'plano': plano,
        'navegador': atividade_navegador,
        'conversation_id': conversation_id,
        'recursos': recursos,
        'reavaliacoes': reavaliacoes,
        'ui': ui,
        'anexos': anexos_metas,
        'workspace': workspace_ativo,
    }

def _prune_old_jobs_locked(now):
    stale = [jid for jid, job in _jobs.items() if job['status'] in ('done', 'error', 'cancelled') and now - job['updated'] > 120]
    for jid in stale:
        _jobs.pop(jid, None)

def _update_job(job_id, **fields):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        novo_passo = fields.get('step')
        if novo_passo and novo_passo != job.get('step'):
            job.setdefault('passos', []).append({'texto': str(novo_passo), 'quando': time.time()})
        job.update(fields)
        job['updated'] = time.time()

def _get_job(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None

def _list_active_jobs(conversation_id=None):
    with _jobs_lock:
        _prune_old_jobs_locked(time.time())
        jobs = [dict(j) for j in _jobs.values() if j['status'] in ('searching', 'thinking')]
    if conversation_id is not None:
        try:
            cid = int(conversation_id)
        except (TypeError, ValueError):
            cid = None
        if cid is not None:
            jobs = [j for j in jobs if j.get('conversation_id') in (None, cid)]
    return jobs

def _run_chat_job(job_id, epoch, user_msg, display_message, context, raw_sources, use_search,
                  search_query, conversation_id=None, anexos_ids=None):
    def passo(texto):
        with _jobs_lock:
            if _chat_epoch != epoch:
                raise _Cancelado()
        _update_job(job_id, status='thinking', step=texto)

    def ao_navegar(atividade):
        """Mostra, ao vivo, o Chromium trabalhando dentro do balão do chat."""
        with _jobs_lock:
            if _chat_epoch != epoch:
                return
            job = _jobs.get(job_id)
            if not job:
                return
            quadros = list((atividade or {}).get('quadros') or [])[-8:]
            job['navegador'] = {
                'url': (atividade or {}).get('url') or '',
                'quadros': quadros,
                'ativo': bool((atividade or {}).get('ativo')),
                'consulta': (atividade or {}).get('consulta') or '',
            }
            if quadros:
                job['capturas'] = quadros[-8:]
            job['updated'] = time.time()

    def ao_progresso(info):
        """Atualiza, ao vivo, o painel de recursos da interface."""
        with _jobs_lock:
            if _chat_epoch != epoch:
                return
            job = _jobs.get(job_id)
            if not job:
                return
            info = dict(info or {})
            job['pesquisa'] = {
                'consulta': info.get('consulta') or '',
                'rodadas': int(info.get('rodadas') or 0),
                'paginas': int(info.get('paginas') or 0),
                'fontes': int(info.get('fontes') or 0),
                'confianca': info.get('confianca') or '',
                'ativo': bool(info.get('ativo', True)),
            }
            recursos = dict(job.get('recursos') or {})
            recursos.update({
                'buscas': int(info.get('rodadas') or 0),
                'rodadas_pesquisa': int(info.get('rodadas') or 0),
                'paginas': int(info.get('paginas') or 0),
                'fontes': recursos.get('fontes') or [],
                'capturas': len(job.get('capturas') or []),
            })
            job['recursos'] = recursos
            job['updated'] = time.time()

    try:
        _update_job(job_id, status='thinking', step='Medindo o esforço necessário...')
        resultado = _gerar_resposta(user_msg, display_message, context, raw_sources,
                                    use_search, search_query, passo=passo, ao_navegar=ao_navegar,
                                    conversation_id=conversation_id, ao_progresso=ao_progresso,
                                    anexos_ids=anexos_ids)
        with _jobs_lock:
            if _chat_epoch != epoch:
                _jobs[job_id]['status'] = 'cancelled'
                _jobs[job_id]['updated'] = time.time()
                return
        _update_job(job_id, status='done', step='Concluído', answer=resultado['answer'],
                    meta=resultado['meta'], message_id=resultado['message_id'],
                    navegador=resultado.get('navegador') or {},
                    recursos=resultado.get('recursos') or {},
                    conversation_id=resultado.get('conversation_id') or conversation_id)
    except _Cancelado:
        _update_job(job_id, status='cancelled', step='Cancelado')
    except Exception as e:
        log_exception('chat.job', e)
        _update_job(job_id, status='error', step='Erro', error=str(e))

def update_memories_async(conversation):
    try:
        c = db()
        existing = [x['content'] for x in c.execute('SELECT content FROM memories ORDER BY id DESC LIMIT 25')]
        c.close()
        instruction = prompts().get('memory', DEFAULT_PROMPTS['memory'])
        existing_txt = '\n'.join('- ' + m for m in existing) if existing else '(nenhuma)'
        user_payload = f"Memórias atuais:\n{existing_txt}\n\nConversa recente:\n{conversation}"
        result = ai_chat([{'role': 'system', 'content': instruction}, {'role': 'user', 'content': user_payload}], max_tokens=220)
        match = re.search(r'\{.*\}', result, re.S)
        if not match:
            return
        choice = json.loads(match.group(0))
        action = str(choice.get('action', 'none')).lower()
        items = choice.get('memories', []) or []
        to_delete = choice.get('delete', []) or []
        if action == 'delete' and not to_delete:
            to_delete = items
        c = db()
        for target in to_delete[:5]:
            if isinstance(target, str) and target.strip():
                c.execute('DELETE FROM memories WHERE content=?', (target.strip(),))
        if action in ('create', 'update'):
            for item in items[:5]:
                if isinstance(item, str) and item.strip():
                    c.execute('INSERT OR IGNORE INTO memories(content,created) VALUES(?,?)', (item.strip()[:500], time.time()))
        c.commit()
        c.close()
    except Exception as e:
        log_exception('memory.background', e)

def _voz_resumida():
    try:
        from backend import voz
        info = voz.disponivel()
        return {'ok': bool(info.get('ok')), 'fala_online': bool(info.get('fala_online')),
                'motor': info.get('motor') or 'windows-winsdk',
                'idioma': voz_idioma(), 'segundos': voz_segundos(),
                'erro': info.get('erro') or '', 'aviso': info.get('aviso') or ''}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': str(e)[:200]}


def _bandeja_resumida():
    try:
        from backend import bandeja
        info = bandeja.disponivel()
        return {'ok': bool(info.get('ok')), 'icone': info.get('icone') or '',
                'erro': info.get('erro') or '', 'ligada': bandeja_ligada()}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': str(e)[:200], 'ligada': bandeja_ligada()}


def _ferramentas_estado(local=True):
    """Estado agregado usado pela aba Ferramentas."""
    ambiente = ferramentas.ambiente()
    instalacoes = ferramentas.resumo_instalacoes()
    jobs = []
    for job in instalacoes['jobs'][-10:]:
        jobs.append({
            'id': job.get('id'),
            'tipo': job.get('tipo'),
            'alvo': job.get('alvo'),
            'status': job.get('status'),
            'etapa': str(job.get('etapa') or '')[:200],
            'erro': str(job.get('erro') or '')[:300],
        })
    return {
        'ambiente': ambiente,
        'navegador': navegador.info(),
        'pesquisa': servico_pesquisa.diagnostico(),
        'permissoes': [{
            'id': p.get('id'),
            'tipo': p.get('tipo'),
            'titulo': p.get('titulo'),
            'detalhe': p.get('detalhe'),
            'alvo': p.get('alvo'),
        } for p in instalacoes['pendentes']],
        'instalacoes': jobs,
        'lembradas': ler_permissoes(),
        'rede': rede_info(local),
        'voz': _voz_resumida(),
        'bandeja': _bandeja_resumida(),
        'auto': {
            'esforco': _modo_esforco(),
            'pesquisa_auto': _pesquisa_automatica_ligada(),
            'rascunho': _rascunho_permitido(),
            'usar_navegador': _navegador_permitido(),
        },
    }

# ---------------------------------------------------------------------------
# Permissões: notificação do sistema operacional quando algo precisa de você
# ---------------------------------------------------------------------------

_notificados = set()
_notif_lock = threading.Lock()
_vigia_permissoes_iniciado = False


def _vigiar_permissoes():
    """Observa pedidos de permissão novos e avisa pelo SO (toast do Windows)."""
    try:
        from backend import notificacao
    except Exception:  # noqa: BLE001 - sem notificação o app segue normal
        notificacao = None
    while True:
        try:
            pendentes = ferramentas.pedidos_pendentes()
            novos = []
            with _notif_lock:
                for pedido in pendentes:
                    pid = str(pedido.get('id') or '')
                    if pid and pid not in _notificados:
                        _notificados.add(pid)
                        novos.append(pedido)
                if len(_notificados) > 200:
                    _notificados.clear()
                    for pedido in pendentes:
                        _notificados.add(str(pedido.get('id') or ''))
            for pedido in novos:
                mensagem = str(pedido.get('titulo') or 'Permissão pendente')[:180]
                log_event('INFO', 'permissoes.notificar', mensagem)
                if notificacao is not None:
                    try:
                        notificacao.notificar(
                            'Art precisa da sua permissão',
                            mensagem + '\nAbra o Art para responder.',
                            chave='pedido-' + str(pedido.get('id')),
                        )
                    except Exception as e:  # noqa: BLE001
                        log_exception('permissoes.toast', e)
        except Exception as e:  # noqa: BLE001
            log_exception('permissoes.watch', e)
        time.sleep(4)


def iniciar_vigia_permissoes():
    global _vigia_permissoes_iniciado
    if _vigia_permissoes_iniciado:
        return
    _vigia_permissoes_iniciado = True
    threading.Thread(target=_vigiar_permissoes, daemon=True, name='art-permissoes').start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a): pass

    # -- acesso ------------------------------------------------------------
    def cliente_local(self):
        """True quando a requisição vem do próprio computador do Art."""
        ip = str(self.client_address[0] or '')
        return ip.startswith('127.') or ip in ('::1', '::ffff:127.0.0.1')

    def codigo_recebido(self):
        enviado = (self.headers.get('X-Art-Codigo') or '').strip()
        if enviado:
            return enviado
        try:
            valores = urllib.parse.parse_qs(urlparse(self.path).query or '')
        except ValueError:
            return ''
        return (valores.get('codigo') or [''])[0].strip()

    def autorizado(self):
        if self.cliente_local():
            return True
        if not exigir_codigo():
            return True
        recebido = self.codigo_recebido()
        if not recebido:
            return False
        return secrets.compare_digest(recebido, codigo_acesso())

    def negar_acesso(self):
        """Devolve True quando a requisição deve parar aqui."""
        if self.autorizado():
            return False
        ip = str(self.client_address[0] or '?')
        if _bloqueado(ip):
            self.send_json({'error': 'Muitas tentativas erradas. Aguarde um minuto.',
                            'requer_codigo': True, 'bloqueado': True}, 429)
            return True
        if self.codigo_recebido():
            registrar_falha_acesso(ip)
        self.send_json({
            'error': 'Código de acesso necessário para entrar pela rede.',
            'requer_codigo': True,
        }, 401)
        return True

    def send_json(self,obj,status=200):
        body=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store'); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Content-Type, X-Art-Codigo'); self.send_header('Access-Control-Allow-Methods','GET,POST,DELETE,OPTIONS'); self.end_headers(); self.wfile.write(body)
    def read(self): return json.loads(self.rfile.read(int(self.headers.get('Content-Length',0)) or 0) or b'{}')
    def do_OPTIONS(self): self.send_response(204); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Content-Type, X-Art-Codigo'); self.send_header('Access-Control-Allow-Methods','GET,POST,DELETE,OPTIONS'); self.send_header('Access-Control-Max-Age','600'); self.end_headers()
    def do_GET(self):
        path=urlparse(self.path).path
        try:
            if path=='/api/health':
                self.send_json({'ok':True})
                return
            if self.negar_acesso():
                return
            if path.startswith('/api/navegador/captura/'):
                quadro = navegador.obter_captura(path.rsplit('/', 1)[-1])
                if not quadro:
                    self.send_json({'error': 'Este quadro expirou.'}, 404)
                    return
                dados = quadro.get('jpeg') or b''
                self.send_response(200)
                self.send_header('Content-Type', 'image/jpeg')
                self.send_header('Content-Length', str(len(dados)))
                self.send_header('Cache-Control', 'private, max-age=600')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(dados)
                return
            if path=='/api/state':
                consulta_qs = urllib.parse.parse_qs(urlparse(self.path).query or '')
                cid_pedido = (consulta_qs.get('conversation_id') or [None])[0]
                c=db()
                conversas=listar_conversas(c)
                conversa=_resolver_conversa(c, cid_pedido)
                conversation_id=conversa['id']
                rows=[dict(x) for x in c.execute(
                    'SELECT m.*, mm.meta AS metadata FROM messages m '
                    'LEFT JOIN message_meta mm ON mm.message_id=m.id '
                    'WHERE m.conversation_id=? ORDER BY m.id DESC LIMIT 120',
                    (conversation_id,))][::-1]
                messages=[]
                for item in rows:
                    raw=item.pop('metadata',None)
                    try: item['meta']=json.loads(raw or '{}')
                    except json.JSONDecodeError: item['meta']={}
                    messages.append(item)
                memories=[dict(x) for x in c.execute('SELECT * FROM memories ORDER BY id DESC')]
                recursos=_recursos_da_conversa(c, conversation_id)
                c.close(); p=config()
                app_cfg={k:v for k,v in p.items('app')} if p.has_section('app') else {}
                local=self.cliente_local()
                ai_cfg={k:p.get('ai',k,fallback='') for k in ('provider','base_url','api_key','model')}
                if not local:
                    # A chave nunca sai do computador do Art.
                    ai_cfg['api_key']=''
                    ai_cfg['api_key_oculta']=True
                self.send_json({
                    'messages':messages,'memories':memories,'config':ai_cfg,'app':app_cfg,
                    'prompts':prompts(),'catalog':catalog(),
                    'conversations':conversas,'conversation_id':conversation_id,'conversa':conversa,
                    'recursos':recursos,
                    'workspace':_workspace_resumo(conversa),
                    'active_jobs':_list_active_jobs(conversation_id),
                    'permissoes':ferramentas.pedidos_pendentes(),
                    'navegador':navegador.info(),'rede':rede_info(local),
                    'esforco':{'modo':conversa.get('effort_mode') or 'auto',
                               'nivel':conversa.get('effort_level') or 0},
                })
            elif path=='/api/workspace':
                consulta_qs = urllib.parse.parse_qs(urlparse(self.path).query or '')
                cid_pedido = (consulta_qs.get('conversation_id') or [None])[0]
                c=db(); conversa=_resolver_conversa(c, cid_pedido); c.close()
                self.send_json({'ok': True, 'conversation_id': conversa['id'],
                                'workspace': _workspace_resumo(conversa)})
            elif path.startswith('/api/anexos/'):
                partes = [p for p in path.split('/') if p]
                anexo_id = partes[2] if len(partes) > 2 else ''
                acao = partes[3] if len(partes) > 3 else ''
                try:
                    from backend import anexos
                    if acao == 'texto':
                        self.send_json(anexos.obter_texto(anexo_id))
                    elif acao == 'arquivo':
                        caminho_arquivo, nome_arquivo = anexos.obter_arquivo(anexo_id)
                        if not caminho_arquivo:
                            self.send_error(404); return
                        dados_arquivo = caminho_arquivo.read_bytes()
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/octet-stream')
                        self.send_header('Content-Length', str(len(dados_arquivo)))
                        self.send_header(
                            'Content-Disposition',
                            "attachment; filename*=UTF-8''" + urllib.parse.quote(nome_arquivo or 'anexo'))
                        self.send_header('Cache-Control', 'no-store')
                        self.end_headers()
                        self.wfile.write(dados_arquivo)
                    else:
                        self.send_error(404)
                except Exception as e:  # noqa: BLE001
                    log_exception('anexos.get', e)
                    self.send_json({'error': str(e)[:300]}, 500)
            elif path=='/api/conversations':
                c=db(); conversas=listar_conversas(c); c.close()
                self.send_json({'conversations':conversas})
            elif path=='/api/rede':
                self.send_json(rede_info(self.cliente_local()))
            elif path.startswith('/api/jobs/'):
                job_id=path.rsplit('/',1)[-1]
                job=_get_job(job_id)
                if not job: self.send_json({'error':'Tarefa não encontrada.'},404); return
                self.send_json({'job':job})
            elif path=='/api/models':
                p=config(); key=p.get('ai','api_key',fallback=''); base=p.get('ai','base_url',fallback='')
                try: models=fetch_models(base,key)
                except ValueError as e: self.send_json({'error':str(e)},400); return
                self.send_json({'models':models})
            elif path=='/api/log':
                self.send_json({'log':LOG_PATH.read_text(encoding='utf-8') if LOG_PATH.exists() else ''})
            elif path=='/api/ferramentas':
                self.send_json(_ferramentas_estado(self.cliente_local()))
            elif path.startswith('/api/ferramentas/jobs/'):
                job=ferramentas.job(path.rsplit('/',1)[-1])
                if not job: self.send_json({'error':'Instalação não encontrada.'},404); return
                self.send_json({'job':job})
            elif path=='/api/notificacao/teste':
                try:
                    from backend import notificacao
                    self.send_json({'notificacao': notificacao.testar()})
                except Exception as e:  # noqa: BLE001
                    self.send_json({'error': str(e)}, 500)
            elif path=='/api/voz/status':
                try:
                    from backend import voz
                    self.send_json(voz.status(idioma=voz_idioma(), segundos=voz_segundos()))
                except Exception as e:  # noqa: BLE001
                    self.send_json({'error': str(e)}, 500)
            elif path=='/api/sandbox':
                try:
                    from backend import sandbox
                    self.send_json(sandbox.estado())
                except Exception as e:  # noqa: BLE001
                    self.send_json({'error': str(e)}, 500)
            elif path=='/api/pensamento/teste':
                try:
                    from backend import agente_web
                    teste_web = agente_web.testar()
                except Exception as e:  # noqa: BLE001
                    teste_web = {'ok': False, 'erro': str(e)}
                try:
                    from backend import voz
                    teste_voz = voz.testar()
                except Exception as e:  # noqa: BLE001
                    teste_voz = {'ok': False, 'erro': str(e)}
                self.send_json({
                    'esforco': esforco_cognitivo.testar(),
                    'raciocinio': raciocinio_estruturado.testar(),
                    'pesquisa': pesquisa_avancada.testar(),
                    'pensador': pensador.testar(),
                    'rethinking': rethinking_api.testar(),
                    'agente_web': teste_web,
                    'voz': teste_voz,
                })
            else: self.send_error(404)
        except Exception as e: log_exception('http.GET '+path,e); self.send_json({'error':str(e)},500)
    def do_POST(self):
        path=urlparse(self.path).path
        try: data=self.read()
        except Exception as e: log_exception('http.parse '+path,e); self.send_json({'error':str(e)},400); return
        try:
            if self.negar_acesso():
                return
            if path=='/api/rede/novo-codigo':
                if not self.cliente_local():
                    self.send_json({'error':'Só o próprio computador pode trocar o código.'},403); return
                self.send_json({'ok':True,'codigo':novo_codigo_acesso(),'rede':rede_info(True)})
            elif path=='/api/rede/exigir-codigo':
                if not self.cliente_local():
                    self.send_json({'error':'Só o próprio computador pode mudar isso.'},403); return
                ligado=bool(data.get('ligado',True))
                definir_exigir_codigo(ligado)
                self.send_json({'ok':True,'rede':rede_info(True)})
            elif path=='/api/models':
                try: models=fetch_models(data.get('base_url',''),data.get('api_key',''))
                except ValueError as e: self.send_json({'error':str(e)},400); return
                self.send_json({'models':models})
            elif path=='/api/client-error':
                msg=str(data.get('message','Erro JavaScript'))[:2000]; details=str(data.get('stack',''))[:6000]
                log_event('ERROR','frontend',msg,details); self.send_json({'ok':True})
            elif path=='/api/config': save_config(data); self.send_json({'ok':True})
            elif path=='/api/prompts':
                if not isinstance(data,dict): self.send_json({'error':'Formato de prompts inválido.'},400); return
                cleaned={str(k).strip():str(v) for k,v in data.items() if str(k).strip()}
                PROMPTS.write_text(json.dumps(cleaned,ensure_ascii=False,indent=2),encoding='utf-8'); self.send_json({'ok':True})
            elif path=='/api/memories':
                content=str(data.get('content','')).strip()
                if not content: self.send_json({'error':'Conteúdo da memória não pode ficar vazio.'},400); return
                c=db(); c.execute('INSERT OR IGNORE INTO memories(content,created) VALUES(?,?)',(content[:500],time.time())); c.commit(); c.close(); self.send_json({'ok':True})
            elif path=='/api/search':
                query=str(data.get('query','')).strip()
                if not query: self.send_json({'error':'Informe o que deseja pesquisar.'},400); return
                nivel=int(data.get('nivel') or data.get('esforco') or 3)
                pacote = _normalizar_pacote_pesquisa(_pesquisar_autonomo(
                    query, nivel=max(1, min(5, nivel)),
                    permitir_interacao=_navegador_permitido() and bool(data.get('interagir', True)),
                ))
                self.send_json({
                    'results': pacote.get('fontes') or [],
                    'contexto': pacote.get('contexto') or '',
                    'rodadas': pacote.get('rodadas') or [],
                    'total_rodadas': pacote.get('total_rodadas') or 1,
                    'paginas': pacote.get('paginas') or 0,
                    'diagnostico': (pacote.get('diagnostico') or {}),
                    'status': (pacote.get('resultado') or {}).get('status') or 'ok',
                    'confianca': pacote.get('confianca') or 'baixa',
                    'lacunas': pacote.get('lacunas') or [],
                    'interacoes': pacote.get('interacoes') or [],
                    'capturas': pacote.get('capturas') or [],
                    'segundos': pacote.get('segundos'),
                })
            elif path=='/api/ferramentas/instalar':
                tipo=str(data.get('tipo','pip')).strip().lower()
                motivo=str(data.get('motivo','')).strip()
                if tipo=='pip':
                    alvo=str(data.get('pacote') or data.get('alvo') or '').strip()
                    self.send_json(ferramentas.instalar_pacote(alvo, motivo=motivo)); return
                if tipo=='programa':
                    alvo=str(data.get('nome') or data.get('alvo') or '').strip()
                    self.send_json(ferramentas.instalar_programa(alvo, motivo=motivo)); return
                if tipo=='chromium':
                    self.send_json(navegador.preparar()); return
                if tipo=='download':
                    alvo=str(data.get('nome') or '').strip()
                    origem=str(data.get('url') or '').strip()
                    self.send_json(ferramentas.registrar_programa_portatil(alvo, origem, motivo=motivo)); return
                self.send_json({'error':'Tipo de instalação desconhecido.'},400)
            elif path=='/api/ferramentas/aprovar':
                pedido_id=str(data.get('id','')).strip()
                if not pedido_id: self.send_json({'error':'Informe o pedido.'},400); return
                resultado=ferramentas.resolver(pedido_id, bool(data.get('aprovado')), bool(data.get('lembrar')))
                self.send_json(resultado)
            elif path=='/api/ferramentas/cancelar':
                self.send_json({'ok': ferramentas.cancelar(str(data.get('id','')).strip())})
            elif path=='/api/ferramentas/limpar-chromium':
                self.send_json(navegador.limpar())
            elif path=='/api/ferramentas/limpar-vendor':
                self.send_json(ferramentas.limpar_vendor())
            elif path=='/api/ferramentas/limpar-cache':
                servico_pesquisa.limpar_cache()
                self.send_json({'ok': True, 'temporarios': servico_pesquisa.limpar_temporarios()})
            elif path=='/api/voz/ativar':
                if not self.cliente_local():
                    self.send_json({'error': 'A fala online só pode ser ativada no próprio computador.'}, 403)
                    return
                try:
                    from backend import voz
                    resultado = voz.ativar_fala_online()
                    if resultado.get('ok'):
                        resultado['status'] = voz.status(idioma=voz_idioma(),
                                                        segundos=voz_segundos())
                    self.send_json(resultado)
                except Exception as e:  # noqa: BLE001
                    self.send_json({'ok': False, 'erro': str(e)[:300]}, 500)
            elif path=='/api/voz/ouvir':
                try:
                    from backend import voz
                    pedido_segundos = data.get('segundos') or voz_segundos()
                    self.send_json(voz.ouvir(segundos=int(pedido_segundos),
                                             idioma=voz_idioma()))
                except Exception as e:  # noqa: BLE001
                    self.send_json({'ok': False, 'erro': str(e)[:300]}, 500)
            elif path in ('/api/sandbox/preparar', '/api/sandbox/criar'):
                if not self.cliente_local():
                    self.send_json({'error': 'O Python sandbox só pode ser preparado no próprio computador.'}, 403)
                    return
                try:
                    self.send_json(ferramentas.preparar_sandbox())
                except Exception as e:  # noqa: BLE001
                    self.send_json({'ok': False, 'erro': str(e)[:300]}, 500)
            elif path=='/api/sandbox/limpar':
                if not self.cliente_local():
                    self.send_json({'error': 'O Python sandbox só pode ser apagado no próprio computador.'}, 403)
                    return
                try:
                    self.send_json(ferramentas.limpar_sandbox())
                except Exception as e:  # noqa: BLE001
                    self.send_json({'ok': False, 'erro': str(e)[:300]}, 500)
            elif path=='/api/anexos':
                nome = str(data.get('nome') or 'arquivo')[:200]
                codificado = data.get('dados_base64') or data.get('base64') or ''
                if not codificado:
                    self.send_json({'ok': False, 'erro': 'arquivo vazio'}, 400); return
                try:
                    bytes_arquivo = base64.b64decode(str(codificado), validate=False)
                except Exception:
                    self.send_json({'ok': False, 'erro': 'base64 inválido'}, 400); return
                try:
                    from backend import anexos
                    self.send_json(anexos.salvar(nome, bytes_arquivo, origem='chat'))
                except Exception as e:  # noqa: BLE001
                    log_exception('anexos.salvar', e)
                    self.send_json({'ok': False, 'erro': str(e)[:300]}, 500)
            elif path=='/api/workspace':
                if not self.cliente_local():
                    self.send_json({'error': 'O Workspace só pode ser escolhido no próprio computador.'}, 403)
                    return
                cid = data.get('conversation_id')
                c = db()
                conversa = _resolver_conversa(c, cid)
                entrada = data.get('caminho')
                caminho = _workspace_caminho(entrada)
                if entrada and not caminho:
                    c.close()
                    self.send_json({'ok': False,
                                    'erro': 'a pasta informada não existe ou não é um caminho absoluto'},
                                   400)
                    return
                conversa = atualizar_conversa(c, conversa['id'], workspace=caminho)
                c.close()
                self.send_json({'ok': True, 'conversation': conversa,
                                'workspace': _workspace_resumo(conversa)})
            elif path=='/api/workspace/selecionar':
                if not self.cliente_local():
                    self.send_json({'error': 'A escolha de pasta só funciona no próprio computador.'}, 403)
                    return
                caminho = _selecionar_pasta_windows()
                self.send_json({'ok': bool(caminho), 'caminho': caminho,
                                'cancelado': not bool(caminho)})
            elif path=='/api/conversations':
                c=db()
                conversa=criar_conversa(c, str(data.get('title') or 'Nova conversa'))
                conversas=listar_conversas(c); c.close()
                self.send_json({'ok':True,'conversation':conversa,'conversations':conversas})
            elif path.startswith('/api/conversations/'):
                cid=path.rsplit('/',1)[-1]
                c=db()
                conversa=atualizar_conversa(c, cid, titulo=data.get('title'),
                                            effort_mode=data.get('effort_mode'),
                                            workspace=(data.get('workspace')
                                                       if 'workspace' in data else None))
                conversas=listar_conversas(c); c.close()
                if not conversa:
                    self.send_json({'error':'Conversa não encontrada.'},404); return
                self.send_json({'ok':True,'conversation':conversa,'conversations':conversas})
            elif path=='/api/chat':
                user=str(data.get('message','')).strip(); context=str(data.get('context','')).strip(); display_message=str(data.get('display_message',user)).strip()
                if not user: self.send_json({'error':'Mensagem vazia.'},400); return
                use_search=bool(data.get('search')) if 'search' in data else False
                search_query=str(data.get('search_query',user)).strip()
                voice_transcript=str(data.get('voice_transcript','')).strip()[:2000]
                raw_sources=data.get('sources',[])
                anexos_ids = [str(x) for x in (data.get('anexos') or []) if str(x).strip()][:12]
                anexos_meta = []
                if anexos_ids:
                    try:
                        from backend import anexos as modulo_anexos
                        anexos_meta = modulo_anexos.descrever(anexos_ids)
                    except Exception as e:  # noqa: BLE001
                        log_exception('chat.anexos.meta', e)
                c=db()
                conversa=_resolver_conversa(c, data.get('conversation_id'))
                conversation_id=conversa['id']
                u_cur=c.execute('INSERT INTO messages(role,content,created,conversation_id) VALUES(?,?,?,?)',
                                ('user',display_message,time.time(),conversation_id))
                meta_usuario = {}
                if voice_transcript:
                    meta_usuario['voice'] = voice_transcript
                if anexos_meta:
                    meta_usuario['anexos'] = anexos_meta
                if meta_usuario:
                    c.execute('INSERT INTO message_meta(message_id,meta) VALUES(?,?)',
                              (u_cur.lastrowid, json.dumps(meta_usuario, ensure_ascii=False)))
                primeiro = conversa.get('message_count', 0) == 0
                tocar_conversa(c, conversation_id, nivel=None,
                               titulo=_titulo_da_mensagem(display_message) if primeiro else None)
                c.commit()
                if data.get('async'):
                    c.close()
                    now=time.time(); job_id=uuid.uuid4().hex[:12]
                    initial_status='thinking'
                    initial_step='Medindo o esforço necessário...'
                    with _jobs_lock:
                        _prune_old_jobs_locked(now)
                        epoch=_chat_epoch
                        job={'id':job_id,'status':initial_status,'step':initial_step,
                             'display_message':display_message,'created':now,'updated':now,
                             'answer':'','meta':{},'error':'','passos':[{'texto':initial_step,'quando':now}],
                             'navegador':{'url':'','quadros':[],'ativo':False},'recursos':{},
                             'pesquisa':{},'capturas':[],'conversation_id':conversation_id,
                             'anexos':anexos_meta}
                        _jobs[job_id]=job
                    threading.Thread(target=_run_chat_job,args=(job_id,epoch,user,display_message,context,raw_sources,use_search,search_query,conversation_id,anexos_ids),daemon=True,name=f'chat-job-{job_id}').start()
                    self.send_json({'job_id':job_id,'status':initial_status,'step':initial_step,
                                    'conversation_id':conversation_id},202); return
                try:
                    resultado=_gerar_resposta(user,display_message,context,raw_sources,
                                              use_search,search_query,conversation_id=conversation_id,
                                              anexos_ids=anexos_ids)
                finally:
                    c.close()
                self.send_json({'answer':resultado['answer'],'meta':resultado['meta'],
                                'conversation_id':resultado.get('conversation_id')})
            else: self.send_error(404)
        except Exception as e: log_exception('http.POST '+path,e); self.send_json({'error':str(e)},500)
    def do_DELETE(self):
        global _chat_epoch
        path=urlparse(self.path).path
        consulta_qs = urllib.parse.parse_qs(urlparse(self.path).query or '')
        try:
            if self.negar_acesso():
                return
            if path.startswith('/api/anexos/'):
                try:
                    from backend import anexos
                    self.send_json(anexos.remover(path.rstrip('/').rsplit('/', 1)[-1]))
                except Exception as e:  # noqa: BLE001
                    self.send_json({'ok': False, 'erro': str(e)[:300]}, 500)
                return
            c=db()
            if path.startswith('/api/conversations/'):
                cid=path.rsplit('/',1)[-1]
                with _jobs_lock:
                    _chat_epoch += 1
                    try:
                        alvo_id=int(cid)
                    except (TypeError, ValueError):
                        alvo_id=None
                    for job in _jobs.values():
                        if job['status'] in ('searching','thinking') and (
                                alvo_id is None or job.get('conversation_id') == alvo_id):
                            job['status']='cancelled'; job['updated']=time.time()
                restantes, recriada = apagar_conversa(c, cid)
                c.close()
                if restantes is None:
                    self.send_json({'error':'Conversa não encontrada.'},404); return
                self.send_json({'ok':True,'conversations':restantes,
                                'conversation_id':restantes[0]['id'],
                                'recriada':bool(recriada)})
                return
            if path.startswith('/api/memories/'): c.execute('DELETE FROM memories WHERE id=?',(path.rsplit('/',1)[-1],))
            elif path=='/api/chat':
                cid_pedido = (consulta_qs.get('conversation_id') or [None])[0]
                conversa=_resolver_conversa(c, cid_pedido)
                conversation_id=conversa['id']
                with _jobs_lock:
                    _chat_epoch += 1
                    for job in _jobs.values():
                        if job['status'] in ('searching','thinking') and job.get('conversation_id') == conversation_id:
                            job['status']='cancelled'; job['updated']=time.time()
                c.execute('DELETE FROM message_meta WHERE message_id IN '
                          '(SELECT id FROM messages WHERE conversation_id=?)',(conversation_id,))
                c.execute('DELETE FROM messages WHERE conversation_id=?',(conversation_id,))
                c.execute('UPDATE conversations SET updated=? WHERE id=?',(time.time(),conversation_id))
            else: c.close(); self.send_error(404); return
            c.commit(); c.close(); self.send_json({'ok':True})
        except Exception as e: log_exception('http.DELETE '+path,e); self.send_json({'error':str(e)},500)

def run(port=None, ready_event=None):
    iniciar_vigia_permissoes()
    escuta = host_bind()
    porta = int(port or porta_api())
    try:
        server = ThreadingHTTPServer((escuta, porta), Handler)
    except OSError as e:
        log_event('ERROR', 'rede.bind', f'Não foi possível escutar em {escuta}:{porta}: {e}')
        raise
    log_event('INFO', 'rede.bind', 'API escutando em {}:{}'.format(escuta, porta))
    for url in lan_urls():
        log_event('INFO', 'rede.url', 'Acesso pela rede: ' + url)
    if exigir_codigo():
        log_event('INFO', 'rede.codigo', 'Código de acesso para outros aparelhos: ' + codigo_acesso())
    if ready_event is not None:
        ready_event.set()
    try: server.serve_forever()
    except Exception as e: log_exception('backend.server',e); raise
    finally:
        server.server_close()
        navegador.fechar()
