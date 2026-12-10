# -*- coding: utf-8 -*-
"""Bandeja do sistema (os "ícones ocultos" do Windows).

Quando a janela do Art é minimizada, ela some da barra de tarefas e vai para a
bandeja, com um menu para reabrir ou sair. O ícone usado é `data/icon.ico` —
um recurso de `data/`, não código.

Se a bandeja não estiver disponível (pystray/Pillow ausentes ou sistema sem
bandeja), `iniciar` devolve False e o programa continua minimizando normal.
"""

from __future__ import annotations

import threading

from backend import paths

_estado = {'icone': None, 'thread': None, 'lock': threading.Lock()}


def disponivel() -> dict:
    """Diz se a bandeja pode ser usada nesta máquina."""
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': '{}: {}'.format(type(e).__name__, e),
                'icone': str(paths.icone_path())}
    return {'ok': True, 'erro': '', 'icone': str(paths.icone_path())}


def _imagem():
    """Imagem do ícone: usa data/icon.ico e cai num desenho simples se faltar."""
    from PIL import Image, ImageDraw

    caminho = paths.icone_path()
    try:
        if caminho.is_file():
            imagem = Image.open(caminho)
            imagem.load()
            return imagem
    except Exception:  # noqa: BLE001 - ícone é decoração, nunca impede o app
        pass
    imagem = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    desenho = ImageDraw.Draw(imagem)
    desenho.rounded_rectangle([2, 2, 61, 61], radius=14, fill=(38, 39, 34, 255))
    desenho.polygon([(32, 10), (38, 26), (54, 32), (38, 38), (32, 54),
                     (26, 38), (10, 32), (26, 26)], fill=(243, 238, 219, 255))
    return imagem


def ativa() -> bool:
    with _estado['lock']:
        return _estado['icone'] is not None


def iniciar(ao_restaurar, ao_sair, titulo: str = 'Art Agent',
            dica: str = 'Art Agent — clique para reabrir') -> bool:
    """Cria o ícone na bandeja. Retorna False se não for possível."""
    if not disponivel()['ok']:
        return False
    with _estado['lock']:
        if _estado['icone'] is not None:
            return True
        try:
            import pystray
            from pystray import Menu, MenuItem
        except Exception:  # noqa: BLE001
            return False

        def _abrir(icone=None, item=None):
            _encerrar_icone()
            try:
                ao_restaurar()
            except Exception:  # noqa: BLE001 - restaurar é best-effort
                pass

        def _sair(icone=None, item=None):
            _encerrar_icone()
            try:
                ao_sair()
            except Exception:  # noqa: BLE001
                pass

        try:
            icone = pystray.Icon(
                'art-agent',
                _imagem(),
                titulo,
                menu=Menu(
                    MenuItem('Abrir o Art Agent', _abrir, default=True),
                    MenuItem('Abrir Configurações', _abrir),
                    Menu.SEPARATOR,
                    MenuItem('Sair', _sair),
                ),
            )
        except Exception:  # noqa: BLE001
            return False
        _estado['icone'] = icone
        thread = threading.Thread(target=icone.run, daemon=True, name='art-bandeja')
        _estado['thread'] = thread
        thread.start()
        return True


def _encerrar_icone():
    with _estado['lock']:
        icone = _estado['icone']
        _estado['icone'] = None
        _estado['thread'] = None
    if icone is not None:
        try:
            icone.stop()
        except Exception:  # noqa: BLE001
            pass


def parar() -> None:
    """Remove o ícone da bandeja (chamado ao reabrir ou sair)."""
    _encerrar_icone()


def testar() -> dict:
    """Autoteste: bandeja disponível e ícone legível."""
    info = disponivel()
    if not info['ok']:
        return {'ok': False, 'motivo': info['erro']}
    try:
        imagem = _imagem()
        return {'ok': imagem.width >= 16 and imagem.height >= 16,
                'tamanho': list(imagem.size), 'icone': info['icone']}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'motivo': '{}: {}'.format(type(e).__name__, e)}
