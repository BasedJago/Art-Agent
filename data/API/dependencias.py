# -*- coding: utf-8 -*-
"""Pede ao Art que instale o que falta — sempre com a sua permissão.

Esta API é a ponte entre o modelo e o `backend/ferramentas.py`. Ela permite que
o próprio programa resolva dependências sozinho, mas **nunca** instala nada em
silêncio: toda chamada devolve um pedido de permissão com ID, título e um
detalhe legível que a interface mostra para você aprovar ou recusar.

Para que serve:
* uma API criada pelo Art importa uma biblioteca que não existe → o Art instala
  em `data/vendor` depois que você aprova;
* falta uma ferramenta de sistema (ex.: um conversor de PDF) → o Art pede para
  instalar pelo gerenciador de programas;
* falta o Chromium próprio → o Art pede para baixar.
"""

import re

from backend import ferramentas

API_PROMPT = {
    'rascunho': 'Verifica e solicita a instalação de bibliotecas Python (pip, em data/vendor) e de programas do sistema (winget/choco/scoop), sempre criando um pedido de permissão que o usuário aprova na interface. Nunca instala sem autorização.',
    'como_ativar': 'Use verificar() antes de escrever uma API que dependa de biblioteca externa. Se faltar, chame instalar() ou garantir(). Para programas de sistema use instalar_programa(). Exemplo em <art_actions>: {"type": "install_python", "pacote": "trafilatura", "motivo": "extrair artigos melhores"}.',
    'formato_resposta': 'verificar -> dict(disponivel, modulo, versao, recomendacao). instalar/garantir -> dict(status, mensagem, pedido{id,titulo,detalhe}, job_id) — status pode ser disponivel, permissao_pendente, instalando, indisponivel, sem_internet ou invalido. ambiente -> dict com python, pip, internet, pastas e módulos.',
    'como_interpretar': 'status=permissao_pendente significa que o usuário precisa confirmar: avise isso e NUNCA diga que já instalou. status=instalando indica job em andamento; o resultado só vale depois de concluído. status=indisponivel ou sem_internet significa limitação do ambiente: explique e ofereça alternativa sem a biblioteca.',
}

_URL_RE = re.compile(r'^[a-z0-9][a-z0-9._-]*$', re.I)


def ambiente():
    """Retrato do ambiente: Python, pip, internet, pastas e módulos detectados."""
    return ferramentas.ambiente()


def verificar(modulo):
    """Diz se o módulo Python `modulo` pode ser importado agora."""
    nome = str(modulo or '').strip()
    if not _URL_RE.match(nome):
        return {'disponivel': False, 'modulo': nome, 'versao': None,
                'erro': 'Nome de módulo inválido.'}
    disponivel = ferramentas.modulo_disponivel(nome)
    return {
        'disponivel': disponivel,
        'modulo': nome,
        'versao': ferramentas.versao_modulo(nome) if disponivel else None,
        'recomendacao': ('já instalado' if disponivel
                         else 'chame instalar("%s") para pedir permissão' % nome),
    }


def instalar(pacote, motivo=''):
    """Cria o pedido de permissão para instalar um pacote pip em data/vendor."""
    return ferramentas.instalar_pacote(str(pacote or '').strip(), motivo=str(motivo or ''))


def garantir(modulo, pacote=None, motivo=''):
    """Verifica e, se faltar, cria o pedido de instalação — em um passo."""
    return ferramentas.garantir_modulo(
        str(modulo or '').strip(),
        pacote=str(pacote).strip() if pacote else None,
        motivo=str(motivo or ''),
    )


def instalar_programa(nome, motivo=''):
    """Cria o pedido de permissão para instalar um programa do sistema."""
    return ferramentas.instalar_programa(str(nome or '').strip(), motivo=str(motivo or ''))


def baixar_chromium():
    """Cria o pedido de permissão para baixar o Chromium próprio do Art."""
    from backend import navegador
    return navegador.preparar()


def testar():
    """Autoteste offline: só verifica módulos que já existem no ambiente."""
    ambiente_atual = ambiente()
    return {
        'ok': bool(ambiente_atual.get('python', {}).get('executavel')),
        'python': ambiente_atual.get('python'),
        'pip': ambiente_atual.get('pip'),
        'modulos': ambiente_atual.get('modulos'),
        'vendor': ambiente_atual.get('vendor'),
    }
