# -*- coding: utf-8 -*-
"""Notificações nativas do sistema (toast do Windows) para o Art.

Quando o programa precisa avisar algo sem depender da interface — permissão
pendente, tarefa concluída, pesquisa demorada — ele chama `notificar(...)`.

No Windows a notificação é um *toast* real do sistema, feito com as APIs
WinRT (`Windows.UI.Notifications`) via **Windows PowerShell 5.1**, que já vem
instalado. O PowerShell é chamado em um processo separado, escondido, com
timeout curto, dentro de uma thread daemon: `notificar` retorna na hora e nunca
trava o aplicativo.

Detalhes importantes:

* AUMID fixo do Windows PowerShell, para o toast ser aceito pelo Windows:
  ``{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe``.
* O XML do toast é montado em Python, com título/corpo escapados, e enviado em
  base64 (UTF-8) para o PowerShell — nenhum problema de aspas/acentos.
* Se o toast falhar, cai no som do sistema (`winsound.MessageBeep`).
* Deduplicação: a mesma ``chave`` não notifica de novo por 10 minutos
  (thread-safe), para não inundar o usuário em um laço.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import threading
import time

AUMID = r'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
_TTL_DEDUP = 600.0
_TIMEOUT_TOAST = 6.0
_TIMEOUT_DISPONIVEL = 8.0

_lock = threading.Lock()
_dedup = {}                     # chave -> quando notificou
_estado = {'testado': False, 'ok': False, 'metodo': '', 'erro': '', 'ps': ''}
_threads = []


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _sistema_windows() -> bool:
    return sys.platform.startswith('win')


def _powershell() -> str:
    """Caminho do Windows PowerShell 5.1 (`powershell.exe`)."""
    candidatos = [
        os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                     r'System32\WindowsPowerShell\v1.0\powershell.exe'),
        shutil.which('powershell.exe') or '',
        shutil.which('powershell') or '',
    ]
    for item in candidatos:
        if item and os.path.isfile(item):
            return item
    return ''


def _xml_escapar(texto) -> str:
    """Escapa um texto para dentro do XML do toast."""
    base = str(texto or '')
    base = base.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    base = base.replace('"', '&quot;').replace("'", '&apos;')
    return base


def _xml_toast(titulo: str, mensagem: str, som: bool) -> str:
    """XML ToastGeneric com título/corpo (limita tamanho e remove controle)."""
    titulo = ' '.join(str(titulo or 'Art Agent').split())[:120] or 'Art Agent'
    corpo = ' '.join(str(mensagem or '').split())[:400]
    audio = ('<audio src="ms-winsoundevent:Notification.Default" />'
             if som else '<audio silent="true" />')
    textos = ['<text>{}</text>'.format(_xml_escapar(titulo))]
    if corpo:
        textos.append('<text>{}</text>'.format(_xml_escapar(corpo)))
    return (
        '<toast scenario="default"><visual><binding template="ToastGeneric">'
        + ''.join(textos)
        + '</binding></visual>' + audio + '</toast>'
    )


def _script_powershell(xml: str) -> str:
    """Script PS 5.1 que registra/exibe o toast via WinRT."""
    b64 = base64.b64encode((xml or '').encode('utf-8')).decode('ascii')
    return '''
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xmlTexto = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}'))
$documento = New-Object Windows.Data.Xml.Dom.XmlDocument
$documento.LoadXml($xmlTexto)
$toast = New-Object Windows.UI.Notifications.ToastNotification $documento
$notificador = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{aumid}')
$notificador.Show($toast)
Write-Output 'TOAST_OK'
'''.format(b64=b64, aumid=AUMID)


def _executar_powershell(script: str, timeout: float, marcador: str = 'TOAST_OK') -> tuple:
    """Roda o PowerShell escondido e devolve (ok, saida, erro)."""
    ps = _powershell()
    if not ps:
        return False, '', 'powershell.exe não encontrado'
    comando = [
        ps,
        '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
        '-WindowStyle', 'Hidden',
    ]
    try:
        codificado = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    except Exception:  # noqa: BLE001 - fallback para -Command
        comando += ['-Command', script]
    else:
        comando += ['-EncodedCommand', codificado]
    try:
        processo = subprocess.run(
            comando,
            timeout=timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
    except subprocess.TimeoutExpired:
        return False, '', 'toast não respondeu em {:.0f}s'.format(timeout)
    except OSError as exc:
        # Ambientes que bloqueiam pipes (sandbox): tenta sem capturar saída.
        try:
            processo = subprocess.run(
                comando,
                timeout=timeout,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc2:  # noqa: BLE001
            return False, '', 'falha ao chamar PowerShell: {} / {}'.format(exc, exc2)
        return processo.returncode == 0, '', '' if processo.returncode == 0 else 'código {}'.format(processo.returncode)
    saida = (processo.stdout or '').strip()
    erro = (processo.stderr or '').strip()
    if erro.startswith('#< CLIXML'):
        # Registros de progresso do primeiro uso do PowerShell não são falha.
        erro = erro.split('<S S="Error">', 1)[1].replace('</S>', '') if '<S S="Error">' in erro else ''
    ok = processo.returncode == 0 and (not marcador or marcador in saida)
    return ok, saida, erro


def _beep() -> bool:
    """Fallback: som de notificação do próprio Windows."""
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        return True
    except Exception:  # noqa: BLE001 - sem áudio é só sem som
        return False


def _dedup_permitido(chave: str) -> bool:
    """True se pode notificar; marca a chave quando autorizado."""
    if not chave:
        return True
    agora = time.time()
    with _lock:
        for antiga in [k for k, quando in _dedup.items() if agora - quando > _TTL_DEDUP]:
            _dedup.pop(antiga, None)
        quando = _dedup.get(chave)
        if quando is not None and agora - quando < _TTL_DEDUP:
            return False
        _dedup[chave] = agora
        return True


# ---------------------------------------------------------------------------
# Envio (roda na thread daemon)
# ---------------------------------------------------------------------------

def _enviar(titulo: str, mensagem: str, som: bool, ao_terminar=None) -> dict:
    """Tenta o toast; devolve também o resultado. Nunca levanta."""
    inicio = time.time()
    resultado = {'ok': False, 'metodo': 'nenhum', 'erro': '', 'saida': ''}
    try:
        if _sistema_windows():
            xml = _xml_toast(titulo, mensagem, som)
            ok, saida, erro = _executar_powershell(_script_powershell(xml), _TIMEOUT_TOAST)
            if ok:
                resultado.update({'ok': True, 'metodo': 'toast', 'saida': saida})
            else:
                resultado['erro'] = (erro or 'toast recusado pelo Windows')[:400]
        else:
            resultado['erro'] = 'toast nativo disponível apenas no Windows'
    except Exception as exc:  # noqa: BLE001
        resultado['erro'] = '{}: {}'.format(type(exc).__name__, str(exc)[:300])

    if not resultado['ok']:
        if _beep():
            resultado.update({'ok': True, 'metodo': 'som'})
        else:
            resultado['metodo'] = 'nenhum'
    resultado['duracao'] = round(time.time() - inicio, 2)
    if ao_terminar:
        try:
            ao_terminar(resultado)
        except Exception:  # noqa: BLE001 - callback opcional
            pass
    return resultado


def notificar(titulo: str, mensagem: str, som: bool = True, chave: str = '') -> dict:
    """Notifica o usuário e **retorna imediatamente** (envio em thread daemon).

    ``chave`` deduplica: o mesmo assunto não repete por 10 minutos.
    Retorno: ``{'ok', 'metodo', 'duplicado', 'thread', 'erro'}`` — ``ok`` indica
    que o envio foi *agendado* com sucesso, não que o toast já apareceu.
    """
    chave = str(chave or '')
    if not _dedup_permitido(chave):
        return {'ok': True, 'metodo': 'dedup', 'duplicado': True,
                'thread': False, 'erro': ''}
    if not _sistema_windows():
        return {'ok': False, 'metodo': 'nenhum', 'duplicado': False,
                'thread': False, 'erro': 'notificações nativas apenas no Windows'}
    thread = threading.Thread(
        target=_enviar, args=(str(titulo or ''), str(mensagem or ''), bool(som)),
        daemon=True, name='art-notificacao',
    )
    try:
        thread.start()
    except Exception as exc:  # noqa: BLE001 - sem thread, tenta o som na hora
        _beep()
        return {'ok': False, 'metodo': 'som', 'duplicado': False,
                'thread': False, 'erro': str(exc)[:200]}
    with _lock:
        _threads.append(thread)
        if len(_threads) > 16:
            _threads[:] = [t for t in _threads if t.is_alive()][-8:]
    return {'ok': True, 'metodo': 'toast', 'duplicado': False,
            'thread': True, 'erro': ''}


def disponivel() -> dict:
    """Diz se há como notificar: ``{'ok', 'metodo', 'erro'}``."""
    metodo = 'nenhum'
    erro = ''
    if not _sistema_windows():
        return {'ok': False, 'metodo': metodo,
                'erro': 'notificações nativas apenas no Windows'}
    ps = _powershell()
    if not ps:
        return {'ok': False, 'metodo': metodo, 'erro': 'powershell.exe não encontrado'}
    metodo = 'toast'
    if not _estado['testado']:
        # Valida uma única vez se o WinRT carrega nesta máquina.
        script = ("[void][Windows.UI.Notifications.ToastNotificationManager, "
                  "Windows.UI.Notifications, ContentType = WindowsRuntime]; "
                  "Write-Output 'WINRT_OK'")
        ok, saida, detalhe = _executar_powershell(script, _TIMEOUT_DISPONIVEL,
                                                   marcador='WINRT_OK')
        with _lock:
            _estado['testado'] = True
            _estado['ps'] = ps
            _estado['ok'] = bool(ok)
            _estado['metodo'] = 'toast' if ok else 'som'
            _estado['erro'] = '' if ok else (detalhe or 'WinRT indisponível')
        if not ok and not _beep():
            metodo = 'nenhum'
    with _lock:
        estado = dict(_estado)
    if estado.get('ok'):
        return {'ok': True, 'metodo': 'toast', 'erro': ''}
    if _pode_som():
        return {'ok': True, 'metodo': 'som', 'erro': estado.get('erro') or ''}
    return {'ok': False, 'metodo': 'nenhum', 'erro': estado.get('erro') or 'sem áudio'}


def _pode_som() -> bool:
    try:
        import winsound  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def testar() -> dict:
    """Envia um toast de verdade (sincronamente) e devolve o resultado."""
    inicio = time.time()
    resultado = _enviar(
        'Art Agent — teste de notificação',
        'Se você está vendo este aviso, as notificações do sistema estão funcionando.',
        True,
    )
    resultado['teste'] = True
    resultado['segundos'] = round(time.time() - inicio, 2)
    with _lock:
        _estado.update({
            'testado': True,
            'ok': bool(resultado.get('ok')),
            'metodo': resultado.get('metodo') or '',
            'erro': resultado.get('erro') or '',
            'ps': _powershell(),
        })
    return resultado


def limpar_dedup() -> None:
    """Esquece as chaves de deduplicação (útil em testes)."""
    with _lock:
        _dedup.clear()


if __name__ == '__main__':
    import json
    print(json.dumps({'disponivel': disponivel(), 'teste': testar()},
                     ensure_ascii=False, indent=2))
