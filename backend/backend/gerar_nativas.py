# -*- coding: utf-8 -*-
"""Gera `backend/nativas_embutidas.py` (recursos que o .exe cria em data/).

Este script roda **no build** (install.cmd), antes do PyInstaller. Ele embute
no código do backend somente o que é do PROGRAMA:

* as APIs nativas (a lista fechada abaixo — nunca APIs/skills criadas pelo
  usuário ou pela IA);
* o ícone, o SVG e os textos de referência de `data/`.

Nada de `data/data.db`, `config.ini`, memórias, skills, `.venv` ou qualquer
coisa pessoal entra no executável. Na primeira execução, o Art materializa
esses recursos em `data/` e começa um programa novo.
"""

from __future__ import annotations

import base64
import io
import textwrap
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DATA = RAIZ / 'data'
SAIDA = Path(__file__).resolve().parent / 'nativas_embutidas.py'

# Lista FECHADA das APIs que são código do programa. Não adicione aqui APIs
# criadas pela IA/usuário: elas são dados e devem nascer (ou não) em cada
# instalação.
APIS_NATIVAS = (
    'web_search.py',
    'files.py',
    'fetch_url.py',
    'pesquisa_avancada.py',
    'raciocinio_estruturado.py',
    'esforco_cognitivo.py',
    'dependencias.py',
    'rethinking_api.py',
    'workspace.py',
)

# Recursos visuais/instrucionais mínimos do programa.
ARQUIVOS_EXTRAS = (
    'icon.ico',
    'icone.svg',
    'LEIA-ME-DATA.txt',
    'voz/LEIA-ME.txt',
)


def _montar_pacote() -> str:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as zipado:
        for nome in APIS_NATIVAS:
            origem = DATA / 'API' / nome
            if not origem.is_file():
                raise SystemExit('API nativa ausente: {}'.format(origem))
            zipado.writestr('API/' + nome, origem.read_bytes())
        for nome in ARQUIVOS_EXTRAS:
            origem = DATA / nome
            if not origem.is_file():
                raise SystemExit('Recurso ausente em data/: {}'.format(origem))
            zipado.writestr(nome, origem.read_bytes())
    return base64.b64encode(buffer.getvalue()).decode('ascii')


def gerar(destino: Path | None = None) -> dict:
    """Grava o módulo Python com o pacote embutido. Devolve um resumo."""
    pacote = _montar_pacote()
    linhas = textwrap.wrap(pacote, 120)
    conteudo = (
        '# -*- coding: utf-8 -*-\n'
        '# ARQUIVO GERADO por backend/gerar_nativas.py durante o build.\n'
        '# Não edite à mão: rode `python -m backend.gerar_nativas` para atualizar.\n'
        '# Contém SOMENTE as APIs nativas do programa e recursos visuais básicos;\n'
        '# nunca dados do usuário (skills, memórias, config, banco, .venv).\n'
        '\n'
        'PACOTE = """\n'
        + '\n'.join(linhas)
        + '\n"""\n'
    )
    destino = Path(destino) if destino else SAIDA
    destino.write_text(conteudo, encoding='utf-8')
    return {'ok': True, 'arquivo': str(destino), 'bytes_base64': len(pacote),
            'apis': list(APIS_NATIVAS), 'extras': list(ARQUIVOS_EXTRAS)}


if __name__ == '__main__':
    print(gerar())
