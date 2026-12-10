# -*- coding: utf-8 -*-
"""Converte formatos antigos do Office (.doc/.xls/.ppt) em texto.

Usa o Microsoft Office instalado na máquina, via COM, rodando um script
PowerShell isolado (sem abrir janelas e sem alterar os arquivos originais).
Quando o Office não está instalado, devolve erro claro pedindo para salvar em
.docx/.xlsx/.pptx.
"""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from pathlib import Path

_SCRIPT = r'''
param([string]$Entrada, [string]$Tipo, [string]$Saida)
$ErrorActionPreference = 'Stop'
function Salvar([string]$texto) {
    [IO.File]::WriteAllText($Saida, $texto, (New-Object System.Text.UTF8Encoding($false)))
}
try {
    if ($Tipo -eq 'doc') {
        $app = New-Object -ComObject Word.Application
        $app.Visible = $false
        $app.DisplayAlerts = 0
        $doc = $app.Documents.Open($Entrada, $false, $true)
        $texto = $doc.Content.Text
        $doc.Close(0)
        $app.Quit()
        Salvar $texto
    }
    elseif ($Tipo -eq 'xls') {
        $app = New-Object -ComObject Excel.Application
        $app.Visible = $false
        $app.DisplayAlerts = $false
        $wb = $app.Workbooks.Open($Entrada, 0, $true)
        $partes = New-Object System.Collections.ArrayList
        foreach ($ws in $wb.Worksheets) {
            [void]$partes.Add("## $($ws.Name)")
            try {
                $usado = $ws.UsedRange
                if ($usado) {
                    $linhas = [Math]::Min($usado.Rows.Count, 5000)
                    $colunas = [Math]::Min($usado.Columns.Count, 60)
                    for ($linha = 1; $linha -le $linhas; $linha++) {
                        $valores = New-Object System.Collections.ArrayList
                        for ($col = 1; $col -le $colunas; $col++) {
                            $v = $usado.Cells.Item($linha, $col).Text
                            if ($v) { [void]$valores.Add([string]$v) }
                        }
                        if ($valores.Count -gt 0) { [void]$partes.Add(($valores -join "`t")) }
                    }
                }
            } catch { }
        }
        $wb.Close($false)
        $app.Quit()
        Salvar ($partes -join "`r`n")
    }
    elseif ($Tipo -eq 'ppt') {
        $app = New-Object -ComObject PowerPoint.Application
        $pres = $app.Presentations.Open($Entrada, $true, $false, $false)
        $partes = New-Object System.Collections.ArrayList
        $numero = 1
        foreach ($slide in $pres.Slides) {
            [void]$partes.Add("## Slide $numero")
            $numero = $numero + 1
            foreach ($shape in $slide.Shapes) {
                try {
                    if ($shape.HasTextFrame -and $shape.TextFrame.HasText) {
                        [void]$partes.Add([string]$shape.TextFrame.TextRange.Text)
                    }
                } catch { }
            }
        }
        $pres.Close()
        $app.Quit()
        Salvar ($partes -join "`r`n")
    }
    else { throw "Tipo desconhecido: $Tipo" }
    exit 0
} catch {
    [Console]::Error.Write($_.Exception.Message)
    exit 2
}
'''


def _temporario(sufixo: str) -> Path:
    descritor, nome = tempfile.mkstemp(prefix='art_office_', suffix=sufixo)
    os.close(descritor)
    return Path(nome)


def _script_temporario() -> Path:
    arquivo = _temporario('.ps1')
    arquivo.write_text(_SCRIPT, encoding='utf-8')
    return arquivo


def extrair(caminho) -> tuple:
    """Extrai texto de .doc/.xls/.ppt via Office. Devolve (texto, metodo, erro)."""
    caminho = Path(caminho)
    extensao = caminho.suffix.lower().lstrip('.')
    if extensao not in ('doc', 'xls', 'ppt'):
        return '', '', 'formato não suportado por esta conversão'
    script = _script_temporario()
    saida = _temporario('.txt')
    try:
        try:
            proc = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                 '-File', str(script), '-Entrada', str(caminho),
                 '-Tipo', extensao, '-Saida', str(saida)],
                capture_output=True, text=True, timeout=180,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except subprocess.TimeoutExpired:
            return '', '', 'a conversão do Office demorou demais (arquivo muito grande?)'
        except Exception as e:  # noqa: BLE001
            return '', '', 'não foi possível chamar o Office: {}'.format(e)
        if proc.returncode != 0:
            erro = (proc.stderr or proc.stdout or '').strip()[:300]
            return '', '', 'Microsoft Office não conseguiu converter ({}). ' \
                            'Salve como .docx/.xlsx/.pptx e envie de novo.'.format(erro)
        try:
            texto = saida.read_text(encoding='utf-8', errors='replace')
        except OSError as e:
            return '', '', 'não foi possível ler o texto convertido: {}'.format(e)
        if not texto.strip():
            return '', '', 'o Office abriu o arquivo, mas não havia texto extraível'
        return texto, 'office ({} → texto)'.format(extensao), ''
    finally:
        for arquivo in (script, saida):
            try:
                arquivo.unlink(missing_ok=True)
            except OSError:
                pass


def disponivel() -> dict:
    """Diz se o Microsoft Office (COM) está registrado no Windows."""
    chaves = []
    try:
        import winreg
        for prog in ('Word.Application', 'Excel.Application', 'PowerPoint.Application'):
            try:
                winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog).Close()
                chaves.append(prog)
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        pass
    return {'ok': bool(chaves), 'aplicativos': chaves}
