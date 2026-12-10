import sys, threading, traceback, webbrowser, json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from backend.server import (
    run as run_api, ROOT, log_event, log_exception, close_session_log,
    host_bind, porta_api, porta_ui, lan_urls, exigir_codigo, codigo_acesso,
    bandeja_ligada,
)
from backend import bandeja, paths as art_paths


def _host_do_cabecalho(valor):
    """Extrai só o host do cabeçalho `Host` (que pode trazer porta ou IPv6)."""
    valor = (valor or '').strip()
    if not valor:
        return '127.0.0.1'
    if valor.startswith('['):
        fim = valor.find(']')
        return valor[:fim + 1] if fim > 0 else '127.0.0.1'
    if ':' in valor:
        return valor.rsplit(':', 1)[0]
    return valor


class UIHandler(SimpleHTTPRequestHandler):
    def log_message(self,*args): pass
    def end_headers(self):
        self.send_header('Cache-Control','no-store, no-cache, must-revalidate')
        self.send_header('Pragma','no-cache')
        super().end_headers()

    def do_GET(self):
        # A interface é estática e não sabe em qual host foi aberta. Este
        # arquivo diz a ela qual endereço usar para chamar a API, para que o
        # mesmo site funcione no PC (127.0.0.1) e no celular (IP da rede).
        if urlparse(self.path).path == '/art-config.js':
            self._servir_boot()
            return
        return super().do_GET()

    def _servir_boot(self):
        host = _host_do_cabecalho(self.headers.get('Host'))
        dados = {
            'apiBase': 'http://{}:{}'.format(host, porta_api()),
            'apiPort': porta_api(),
            'uiPort': porta_ui(),
            'host': host,
        }
        corpo = ('window.__ART_BOOT__ = ' + json.dumps(dados) + ';\n').encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/javascript; charset=utf-8')
        self.send_header('Content-Length', str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)


def _thread_error(args):
    log_event('ERROR',f'thread.{args.thread.name}',str(args.exc_value),''.join(traceback.format_exception(args.exc_type,args.exc_value,args.exc_traceback)))
threading.excepthook=_thread_error


def main():
    api_ready=threading.Event()
    threading.Thread(target=run_api,kwargs={'ready_event':api_ready},daemon=True,name='art-api').start()
    api_ready.wait(timeout=8)

    frontend=Path(getattr(sys,'_MEIPASS',ROOT))/'frontend'
    escuta=host_bind(); porta=porta_ui()
    handler=partial(UIHandler,directory=str(frontend))
    server=ThreadingHTTPServer((escuta,porta),handler)
    url_local='http://127.0.0.1:{}'.format(porta)
    urls_rede=lan_urls()

    log_event('INFO','rede.bind','Interface escutando em {}:{}'.format(escuta,porta))
    log_event('INFO','rede.bind','API escutando em {}:{}'.format(escuta,porta_api()))
    for endereco in urls_rede:
        log_event('INFO','rede.url','Acesso pela rede: '+endereco)

    try:
        pasta_dados = art_paths.data_dir()
        log_event('INFO','dados','Pasta de dados: ' + str(pasta_dados))
        print('Art Agent')
        print('  neste PC : ' + url_local)
        for endereco in urls_rede:
            print('  na rede  : ' + endereco)
        if exigir_codigo():
            print('  codigo   : ' + codigo_acesso())
        print('  dados    : ' + str(pasta_dados))
        if art_paths.usando_fallback_usuario():
            aviso = ('A pasta do programa não permite escrita; usando a pasta '
                     'do usuário: ' + str(pasta_dados))
            log_event('INFO','dados',aviso)
            print('  aviso    : ' + aviso)
        print('  para parar: Ctrl+C')
    except Exception:
        pass

    ui_thread=None
    try:
        try: import webview
        except ImportError:
            log_event('INFO','startup','pywebview não encontrado; abrindo no navegador padrão.')
            webbrowser.open(url_local)
            server.serve_forever()
        else:
            ui_thread=threading.Thread(target=server.serve_forever,daemon=True,name='art-ui'); ui_thread.start()
            janela = webview.create_window('Art Agent',url_local,width=1180,height=780,
                                           min_size=(360,560),background_color='#f6f5f1',
                                           text_select=True)

            def restaurar_janela():
                try: janela.show()
                except Exception: pass
                try: janela.restore()
                except Exception: pass
                log_event('INFO','bandeja','Janela restaurada a partir dos ícones ocultos.')

            def sair_pela_bandeja():
                log_event('INFO','bandeja','Saída solicitada pela bandeja.')
                try: janela.destroy()
                except Exception: pass

            def ao_minimizar():
                # Minimizar = desaparecer da barra de tarefas e ir para a bandeja.
                if not bandeja_ligada():
                    return
                if not bandeja.iniciar(restaurar_janela, sair_pela_bandeja):
                    return
                try:
                    janela.hide()
                except Exception:
                    return
                log_event('INFO','bandeja','Janela minimizada para os ícones ocultos.')

            try:
                janela.events.minimized += ao_minimizar
                janela.events.closing += lambda: bandeja.parar()
            except Exception as e:  # noqa: BLE001 - bandeja é opcional
                log_exception('bandeja.eventos', e)

            try:
                webview.start()
            finally:
                bandeja.parar()
    except KeyboardInterrupt: log_event('INFO','shutdown','Encerramento solicitado pelo usuário.')
    except Exception as e:
        log_exception('startup',e); raise
    finally:
        bandeja.parar()
        # shutdown() must be called from a thread other than serve_forever's thread.
        if ui_thread is not None and ui_thread.is_alive(): server.shutdown()
        server.server_close()
        log_event('INFO','shutdown','Sessão encerrada.')
        close_session_log()

if __name__=='__main__': main()
