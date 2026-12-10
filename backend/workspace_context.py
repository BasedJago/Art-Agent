# -*- coding: utf-8 -*-
"""Contexto do Workspace por thread.

Cada conversa pode ter a sua própria pasta de Workspace. Como uma resposta é
gerada em uma thread própria, o servidor registra a raiz ativa nesta thread
antes de falar com a IA. A API nativa `workspace.py` (em `data/API`) consulta
este contexto — assim duas conversas podem rodar ao mesmo tempo sem uma
"roubar" o Workspace da outra, e nada é persistido globalmente.
"""

from __future__ import annotations

import threading
from pathlib import Path

_local = threading.local()


def definir(caminho) -> str:
    """Define a raiz do Workspace para a thread atual ('' limpa)."""
    texto = str(caminho or '').strip()
    _local.raiz = texto
    return texto


def obter() -> str:
    """Raiz do Workspace da thread atual ('' quando não há)."""
    return str(getattr(_local, 'raiz', '') or '')


def limpar() -> None:
    _local.raiz = ''


def pasta() -> Path | None:
    texto = obter()
    if not texto:
        return None
    try:
        caminho = Path(texto).expanduser().resolve()
    except OSError:
        return None
    return caminho if caminho.is_dir() else None
