from pathlib import Path

# API interna: cria ou sobrescreve arquivos de texto locais no espaço de trabalho.
API_PROMPT = {
    "rascunho": "Cria ou atualiza arquivos de texto locais (como .txt, .md, .py, .json ou .csv), criando diretórios pais automaticamente.",
    "como_ativar": 'Quando o usuário pedir para salvar ou gerar um arquivo local, emita <art_actions>[{"type": "call_api", "name": "files", "function": "salvar_texto", "args": {"caminho": "data/outputs/arquivo.txt", "texto": "conteúdo"}}]</art_actions>.',
    "formato_resposta": "String com o caminho do arquivo salvo no disco (ex.: 'data/outputs/arquivo.txt').",
    "como_interpretar": "Confirme ao usuário o caminho exato retornado pela API e resuma brevemente o que foi gravado."
}


def salvar_texto(caminho, texto):
    """Salva `texto` em UTF-8 no caminho indicado e retorna o caminho gravado."""
    path = Path(caminho)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(texto), encoding='utf-8')
    return str(path)
