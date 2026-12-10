# -*- coding: utf-8 -*-
"""Materializa os recursos nativos do programa dentro de `data/`.

O executável nasce **sem** `data/` nenhum: nem APIs, nem skills, nem memórias,
nem `.venv`. Na primeira execução, este módulo lê o pacote embutido no backend
(`backend/nativas_embutidas.py`, gerado no build) e escreve apenas o que é do
programa:

* `data/API/` — as APIs nativas (lista fechada em `gerar_nativas.py`);
* `data/icon.ico`, `data/icone.svg`, `data/LEIA-ME-DATA.txt`, `data/voz/LEIA-ME.txt`.

Skills, memórias, config, banco, cache e `.venv` começam vazios e são criados
pelo próprio Art conforme o uso — cada instalação é um programa novo.
"""

from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path

from backend import paths

try:  # módulo gerado no build; no código-fonte ele também está presente
    from backend.nativas_embutidas import PACOTE as _PACOTE
except Exception:  # noqa: BLE001 - desenvolvimento sem geração prévia
    _PACOTE = ''


def disponivel() -> bool:
    return bool(_PACOTE)


def materializar(destino: Path | None = None) -> list:
    """Escreve os recursos nativos que ainda não existem em `data/`.

    Nunca sobrescreve: o que o usuário editou ou o Art criou é preservado.
    Devolve a lista de arquivos criados.
    """
    destino = Path(destino) if destino else paths.data_dir()
    if not _PACOTE:
        return []
    try:
        dados = base64.b64decode(_PACOTE.encode('ascii'))
    except Exception:  # noqa: BLE001
        return []
    criados = []
    try:
        with zipfile.ZipFile(io.BytesIO(dados)) as pacote:
            for info in pacote.infolist():
                if info.is_dir():
                    continue
                nome = info.filename.replace('\\', '/')
                if nome.startswith('/') or '..' in nome.split('/'):
                    continue  # pacote inesperado: ignora caminho perigoso
                alvo = destino / nome
                if alvo.exists():
                    continue
                try:
                    alvo.parent.mkdir(parents=True, exist_ok=True)
                    alvo.write_bytes(pacote.read(info))
                    criados.append(str(alvo))
                except OSError:
                    continue
    except (zipfile.BadZipFile, OSError):
        return criados
    return criados


def testar() -> dict:
    """Autoteste: o pacote embutido existe e tem as APIs nativas esperadas?"""
    if not _PACOTE:
        return {'ok': False, 'erro': 'pacote de recursos nativos não foi gerado no build.'}
    try:
        dados = base64.b64decode(_PACOTE.encode('ascii'))
        with zipfile.ZipFile(io.BytesIO(dados)) as pacote:
            nomes = pacote.namelist()
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': '{}: {}'.format(type(e).__name__, str(e)[:200])}
    apis = [n for n in nomes if n.startswith('API/') and n.endswith('.py')]
    return {
        'ok': len(apis) >= 6,
        'apis': apis,
        'arquivos': [n for n in nomes if not n.startswith('API/')],
        'bytes': len(dados),
    }
