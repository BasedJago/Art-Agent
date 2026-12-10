# -*- coding: utf-8 -*-
"""Ditado por voz do Art com o reconhecimento nativo do Windows.

Por que não o reconhecimento do navegador: dentro do WebView2 o Web Speech
API não é suportado e responde "not-allowed". Aqui o Art usa o
``Windows.Media.SpeechRecognition`` (via biblioteca ``winsdk``, que fica em
``data/vendor``) com o microfone padrão do computador — o texto sai pronto,
sem depender do navegador.

Dependências/limites:
- ``winsdk`` instalado em ``data/vendor`` (o Art instala sob permissão);
- o Windows precisa ter o pacote de fala do idioma (pt-BR nesta máquina);
- a opção "Reconhecimento de fala online" do Windows precisa estar aceita
  (o Art oferece ativá-la com um clique; o áudio é enviado aos serviços de
  fala da Microsoft);
- microfone conectado e permitido para aplicativos da área de trabalho.
"""

from __future__ import annotations

import asyncio
import threading
import time

from backend import ferramentas, paths

_IDIOMA_PADRAO = 'pt-BR'
_SEGUNDOS_PADRAO = 12
_CHAVE_FALA_ONLINE = r'Software\Microsoft\Speech_OneCore\Settings\OnlineSpeechPrivacy'

# HRESULTs conhecidos do reconhecedor do Windows.
_ERRO_FALA_ONLINE = -2147199735      # 0x80045509: política de fala online não aceita
_ERRO_OPERACAO = -2146233079         # 0x80131509: estado inválido (constraints não compiladas etc.)

_MENSAGEM_FALA_ONLINE = (
    'O Windows ainda não autorizou o reconhecimento de fala online. '
    'Ative em Configurações > Privacidade e segurança > Fala '
    '(Windows 11) ou Configurações > Privacidade > Fala (Windows 10). '
    'O Art pode ativar isso para você com um clique.')
_MENSAGEM_SEM_MICROFONE = (
    'Nenhuma fala foi reconhecida. Confira se há um microfone conectado e se '
    'Configurações > Privacidade e segurança > Microfone permite aplicativos '
    'da área de trabalho.')

_estado_lock = threading.Lock()
_estado = {'ultimo_erro': '', 'ultima_vez': 0.0, 'ultimo_texto': ''}
_cache_import = {'quando': 0.0, 'ok': False, 'erro': ''}
_CACHE_IMPORT_SEGUNDOS = 120.0


# ---------------------------------------------------------------------------
# Ambiente
# ---------------------------------------------------------------------------

def _importar_winsdk():
    """Importa os tipos do winsdk sob demanda (custa alguns segundos)."""
    ferramentas.garantir_vendor_no_path()
    from winsdk.windows.globalization import Language
    from winsdk.windows.media.speechrecognition import (
        SpeechRecognizer, SpeechRecognitionScenario, SpeechRecognitionTopicConstraint)
    return {
        'Language': Language,
        'SpeechRecognizer': SpeechRecognizer,
        'SpeechRecognitionScenario': SpeechRecognitionScenario,
        'SpeechRecognitionTopicConstraint': SpeechRecognitionTopicConstraint,
    }


def fala_online_aceita() -> bool:
    """Diz se o Windows já aceitou a política de reconhecimento de fala online."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _CHAVE_FALA_ONLINE) as chave:
            valor, _tipo = winreg.QueryValueEx(chave, 'HasAccepted')
            return int(valor) == 1
    except (OSError, ValueError, TypeError):
        return False


def ativar_fala_online() -> dict:
    """Aceita a política de fala online do Windows (a mesma opção das Configurações)."""
    try:
        import winreg
        chave = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _CHAVE_FALA_ONLINE, 0,
                                   winreg.KEY_SET_VALUE | winreg.KEY_READ)
        try:
            winreg.SetValueEx(chave, 'HasAccepted', 0, winreg.REG_DWORD, 1)
        finally:
            chave.Close()
        return {'ok': True,
                'mensagem': 'Reconhecimento de fala online ativado no Windows.'}
    except OSError as e:
        return {'ok': False,
                'erro': 'Não foi possível ativar a fala online do Windows: {}'.format(e)}


def disponivel() -> dict:
    """Retorna o estado do ditado por voz sem abrir o microfone."""
    info = {
        'ok': False,
        'motor': 'windows-winsdk',
        'winsdk': False,
        'fala_online': fala_online_aceita(),
        'idioma_sugerido': _IDIOMA_PADRAO,
        'erro': '',
    }
    agora = time.time()
    if agora - _cache_import['quando'] > _CACHE_IMPORT_SEGUNDOS:
        try:
            _importar_winsdk()
            _cache_import.update({'quando': agora, 'ok': True, 'erro': ''})
        except Exception as e:  # noqa: BLE001
            _cache_import.update({'quando': agora, 'ok': False,
                                  'erro': 'Reconhecimento nativo do Windows indisponível ({}: {}).'.format(
                                      type(e).__name__, str(e)[:200])})
    info['winsdk'] = _cache_import['ok']
    info['ok'] = _cache_import['ok']
    info['erro'] = _cache_import['erro']
    if info['ok'] and not info['fala_online']:
        info['aviso'] = _MENSAGEM_FALA_ONLINE
    return info


def status(idioma: str | None = None, segundos: int | None = None) -> dict:
    info = disponivel()
    info['idioma'] = (idioma or _IDIOMA_PADRAO).strip() or _IDIOMA_PADRAO
    try:
        info['segundos'] = max(4, min(60, int(segundos or _SEGUNDOS_PADRAO)))
    except (TypeError, ValueError):
        info['segundos'] = _SEGUNDOS_PADRAO
    return info


# ---------------------------------------------------------------------------
# Reconhecimento
# ---------------------------------------------------------------------------

async def _reconhecer_async(segundos: int, idioma: str) -> list:
    tipos = _importar_winsdk()
    reconhecedor = tipos['SpeechRecognizer'](tipos['Language'](idioma))
    textos = []
    try:
        restricao = tipos['SpeechRecognitionTopicConstraint'](
            tipos['SpeechRecognitionScenario'].DICTATION, 'ditado')
        reconhecedor.constraints.append(restricao)
        from datetime import timedelta
        try:
            reconhecedor.timeouts.initial_silence_timeout = timedelta(seconds=5)
            reconhecedor.timeouts.end_silence_timeout = timedelta(seconds=1.3)
            reconhecedor.timeouts.babble_timeout = timedelta(seconds=4)
        except Exception:  # noqa: BLE001 - timeouts são ajuste fino
            pass
        # Obrigatório no WinRT antes de reconhecer.
        await reconhecedor.compile_constraints_async()
        limite = time.monotonic() + max(3, int(segundos))
        while time.monotonic() < limite and len(textos) < 6:
            restante = max(1.0, limite - time.monotonic())
            try:
                resultado = await asyncio.wait_for(reconhecedor.recognize_async(), timeout=restante)
            except asyncio.TimeoutError:
                break
            texto = (getattr(resultado, 'text', '') or '').strip() if resultado else ''
            if not texto:
                break  # silêncio: encerra o ditado
            textos.append(texto)
    finally:
        try:
            reconhecedor.close()
        except Exception:  # noqa: BLE001
            pass
    return textos


def _mensagem_do_erro(erro: BaseException) -> tuple:
    """Traduz o erro do WinRT em código + mensagem acionável."""
    winerror = getattr(erro, 'winerror', None)
    texto = str(erro)
    if winerror == _ERRO_FALA_ONLINE or '0x80045509' in texto:
        return 'fala_online', _MENSAGEM_FALA_ONLINE
    if winerror == _ERRO_OPERACAO or '0x80131509' in texto:
        return 'sem_microfone', _MENSAGEM_SEM_MICROFONE
    if 'privacy' in texto.lower() or 'privacidade' in texto.lower():
        return 'fala_online', _MENSAGEM_FALA_ONLINE
    return 'erro', 'Não foi possível ouvir: {}'.format(texto[:300])


def ouvir(segundos: int | None = None, idioma: str | None = None) -> dict:
    """Ouve o microfone e devolve o texto reconhecido.

    Bloqueia até o microfone ficar em silêncio ou o tempo acabar. Nunca levanta.
    """
    idioma = (idioma or _IDIOMA_PADRAO).strip() or _IDIOMA_PADRAO
    try:
        segundos_n = max(4, min(60, int(segundos or _SEGUNDOS_PADRAO)))
    except (TypeError, ValueError):
        segundos_n = _SEGUNDOS_PADRAO
    inicio = time.time()
    info = disponivel()
    if not info['ok']:
        return {'ok': False, 'codigo': 'indisponivel', 'erro': info['erro'],
                'fala_online': info['fala_online'], 'idioma': idioma,
                'segundos': round(time.time() - inicio, 2)}
    if not info['fala_online']:
        return {'ok': False, 'codigo': 'fala_online', 'erro': _MENSAGEM_FALA_ONLINE,
                'fala_online': False, 'idioma': idioma,
                'segundos': round(time.time() - inicio, 2)}

    # O reconhecedor gosta de um thread próprio com event loop limpo.
    resultado = {'textos': [], 'erro': None}

    def corpo():
        try:
            resultado['textos'] = asyncio.run(_reconhecer_async(segundos_n, idioma))
        except BaseException as e:  # noqa: BLE001
            resultado['erro'] = e

    thread = threading.Thread(target=corpo, daemon=True, name='art-voz')
    thread.start()
    thread.join(timeout=segundos_n + 20)

    if resultado['erro'] is not None:
        codigo, mensagem = _mensagem_do_erro(resultado['erro'])
        with _estado_lock:
            _estado['ultimo_erro'] = mensagem
            _estado['ultima_vez'] = time.time()
        return {'ok': False, 'codigo': codigo, 'erro': mensagem,
                'fala_online': True, 'idioma': idioma,
                'segundos': round(time.time() - inicio, 2)}

    textos = [t for t in resultado['textos'] if t]
    texto = ' '.join(textos).strip()
    with _estado_lock:
        _estado['ultima_vez'] = time.time()
        _estado['ultimo_texto'] = texto
        _estado['ultimo_erro'] = '' if texto else _MENSAGEM_SEM_MICROFONE
    if not texto:
        return {'ok': False, 'codigo': 'sem_fala', 'erro': _MENSAGEM_SEM_MICROFONE,
                'fala_online': True, 'idioma': idioma,
                'segundos': round(time.time() - inicio, 2)}
    return {'ok': True, 'texto': texto, 'trechos': textos, 'idioma': idioma,
            'fala_online': True, 'segundos': round(time.time() - inicio, 2)}


def testar() -> dict:
    """Autoteste offline: winsdk, política de fala e compilação das restrições."""
    info = disponivel()
    if not info['ok']:
        return {'ok': False, 'info': info}
    try:
        async def _teste():
            tipos = _importar_winsdk()
            rec = tipos['SpeechRecognizer'](tipos['Language'](_IDIOMA_PADRAO))
            try:
                rec.constraints.append(tipos['SpeechRecognitionTopicConstraint'](
                    tipos['SpeechRecognitionScenario'].DICTATION, 'ditado'))
                estado = await rec.compile_constraints_async()
                return getattr(estado, 'status', None)
            finally:
                try:
                    rec.close()
                except Exception:
                    pass
        estado_compilado = asyncio.run(_teste())
        return {'ok': True, 'info': info, 'restricoes': str(estado_compilado),
                'fala_online': info['fala_online']}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'info': info, 'erro': '{}: {}'.format(type(e).__name__, e)}
