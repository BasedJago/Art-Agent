# -*- coding: utf-8 -*-
"""Pensar e repensar de verdade: orquestra os ciclos reais do Art.

Aqui vive a diferença entre "responder" e "responder com raciocínio auditado".
Tudo é decidido primeiro por heurística pura (custo zero). Só quando o pedido
merece é que uma passada extra de modelo é gasta — e essa passada é um
**rascunho real**, não uma simulação: o texto vem do modelo e é mostrado na
interface na barra "Pensamento".

Ciclos:

1. **Diagnóstico** — `esforco_cognitivo.diagnosticar` decide o nível (1-5).
2. **Pensar** — `raciocinio_estruturado.iniciar` monta as fases. Em nível 4-5
   o modelo escreve um rascunho interno honesto.
3. **Repensar** — `raciocinio_estruturado.revisar` audita o rascunho; as
   perguntas viram instrução de reescrita. Se a segunda versão melhorar, a
   comparação fica registrada.
4. **Auditoria final** — o texto entregue também é auditado, e o resultado
   aparece no metadado da mensagem.

Nenhuma função aqui inventa pensamento: se não houve rascunho, o metadado diz
que não houve.
"""

from __future__ import annotations

import re
import time

from backend import paths  # noqa: F401  (garante data/API no sys.path)

import esforco_cognitivo  # noqa: E402
import raciocinio_estruturado  # noqa: E402


# ---------------------------------------------------------------------------
# Planejamento (custo zero)
# ---------------------------------------------------------------------------

def planejar(mensagem, historico=None, modo: str = 'auto',
             nivel_forcado=None) -> dict:
    """Decide esforço + profundidade + orçamento + rascunho/pesquisa. Nunca chama IA.

    `nivel_forcado` vem da barra de esforço da conversa. Quando ele existe, o
    plano fica fixo: o Art não se autoavalia para cima durante a requisição.
    """
    esforco = esforco_cognitivo.diagnosticar(
        mensagem, historico, modo=modo, nivel_forcado=nivel_forcado)
    plano = raciocinio_estruturado.iniciar(
        mensagem, profundidade=esforco['profundidade'])
    return {
        'esforco': esforco,
        'plano': plano,
        'nivel': esforco['nivel'],
        'profundidade': esforco['profundidade'],
        'usar_pesquisa': esforco['usar_pesquisa'],
        'usar_rascunho': esforco['usar_rascunho'],
        'usar_rethinking': esforco['usar_rethinking'],
        'explicacao': esforco['explicacao'],
        'motivos': esforco['motivos'],
        'intencao': esforco['intencao'],
        'manual': esforco.get('manual', False),
        'orcamento': esforco.get('orcamento') or esforco_cognitivo.orcamento_por_nivel(esforco['nivel']),
        'palavras_chave': esforco.get('palavras_chave') or [],
        'fases': [fase['nome'] for fase in plano.get('fases') or []],
    }


def reavaliar(plano: dict, achados: dict | None = None) -> dict:
    """Autoavaliação no meio da requisição.

    Devolve o nível (possivelmente maior), o novo orçamento, se ainda vale
    pesquisar e os motivos — tudo sem gastar token. Em modo manual devolve o
    mesmo nível e `continuar_pesquisa=False`.
    """
    plano = plano or {}
    ajuste = esforco_cognitivo.reavaliar(plano.get('esforco') or {}, achados)
    novo_nivel = int(ajuste.get('nivel') or plano.get('nivel') or 3)
    mudou = novo_nivel != int(plano.get('nivel') or 0) and not plano.get('manual')
    orcamento = esforco_cognitivo.orcamento_por_nivel(novo_nivel)
    return {
        'nivel': novo_nivel,
        'nivel_anterior': plano.get('nivel'),
        'mudou': mudou,
        'motivos': ajuste.get('motivos') or [],
        'continuar_pesquisa': bool(ajuste.get('continuar_pesquisa')) and not plano.get('manual'),
        'motivo': ajuste.get('motivo') or '',
        'orcamento': orcamento,
    }


def resumo_prompt(plano: dict) -> str:
    """Versão curta do plano para injetar no prompt de sistema."""
    return esforco_cognitivo.resumo_prompt((plano or {}).get('esforco') or {})


# ---------------------------------------------------------------------------
# Ciclo de pensamento
# ---------------------------------------------------------------------------

_INSTRUCAO_RASCUNHO = """[PASSADA INTERNA — RASCUNHO]
Antes de responder ao usuário, escreva seu raciocínio honesto sobre o pedido.
Este texto NÃO será enviado ao usuário: ele serve para você mesmo e será auditado.

Regras:
- Traga fatos que você sabe, hipóteses e o que não sabe.
- Aponte o que pode estar errado no seu próprio raciocínio.
- Quando precisar de fonte, diga "sem fonte" em vez de inventar uma.
- Seja curto: no máximo 12 linhas. Sem markdown decorativo.
- Não escreva a resposta final aqui."""

_INSTRUCAO_REESCRITA = """[PASSADA INTERNA — REPENSAR]
A auditoria abaixo encontrou problemas no seu rascunho. Reescreva seu raciocínio
corrigindo cada ponto. Não mencione a auditoria nem o processo ao usuário.

{auditoria}"""


def instrucao_rascunho(pergunta: str, plano: dict, contexto: str = '', template: str = '') -> str:
    """Mensagem que pede o rascunho interno."""
    partes = [(template or _INSTRUCAO_RASCUNHO).strip(),
              '\nPergunta do usuário:\n' + (pergunta or '').strip()]
    orcamento = (plano or {}).get('orcamento') or {}
    if contexto:
        limite = int(orcamento.get('chars') or 6000)
        partes.append('\nContexto de pesquisa já coletado (use como fato externo):\n'
                      + contexto[:limite])
    esforco = (plano or {}).get('esforco') or {}
    if esforco.get('motivos'):
        partes.append('\nO esforço foi classificado como nível {}/5 porque: {}.'.format(
            esforco.get('nivel', 3), '; '.join(esforco['motivos'][:3])))
    if orcamento and (plano or {}).get('usar_pesquisa'):
        partes.append('O orçamento de pesquisa desta resposta: até {} rodada(s), {} página(s) e '
                      '{} fonte(s). Se o contexto acima for insuficiente, diga exatamente o que '
                      'ainda falta antes de responder.'.format(
                          orcamento.get('rodadas_pesquisa', 1),
                          orcamento.get('max_paginas', 4),
                          orcamento.get('max_fontes', 3)))
    return '\n'.join(partes)


def instrucao_reescrita(auditoria: dict, pergunta: str = '', template: str = '') -> str:
    """Mensagem que transforma a auditoria em correção do raciocínio."""
    plano_reescrita = raciocinio_estruturado.planejar_rethinking(auditoria, pergunta)
    modelo = (template or _INSTRUCAO_REESCRITA)
    if '{auditoria}' in modelo:
        return modelo.replace('{auditoria}', plano_reescrita['prompt'])
    return modelo.strip() + '\n\n' + plano_reescrita['prompt']


def auditar(texto: str, problema: str = '') -> dict:
    """Auditoria heurística pura do texto (custo zero)."""
    return raciocinio_estruturado.revisar(texto, problema)


# ---------------------------------------------------------------------------
# Metadados para a interface
# ---------------------------------------------------------------------------

def _limpar(texto: str, limite: int = 4000) -> str:
    return re.sub(r'\n{3,}', '\n\n', str(texto or '')).strip()[:limite]


def montar_meta(plano: dict, auditoria_final=None, rascunho: str = '',
                auditoria_rascunho=None, comparacao=None, pesquisa=None,
                erro_rascunho: str = '', navegador=None, pesquisa_rodadas=None,
                orcamento=None, reavaliacoes=None, passadas_ia: int = 0,
                recursos=None, requisicoes=None, autonomia=None) -> dict:
    """Constrói o metadado `thinking` e a lista legível de `thoughts`."""
    plano = plano or {}
    esforco = plano.get('esforco') or {}
    orcamento = orcamento or plano.get('orcamento') or {}
    reavaliacoes = list(reavaliacoes or [])
    requisicoes = [
        {
            'tipo': str(r.get('tipo') or 'requisição')[:90],
            'descricao': str(r.get('descricao') or '')[:2200],
            'resposta': str(r.get('resposta') or '')[:5000],
            'erro': str(r.get('erro') or '')[:600],
            'segundos': r.get('segundos'),
            'quando': r.get('quando'),
        }
        for r in (requisicoes or [])[:18] if isinstance(r, dict)
    ]
    autonomia = [
        {
            'numero': c.get('numero'),
            'nivel': c.get('nivel'),
            'solucionado': bool(c.get('solucionado')),
            'certeza': c.get('certeza'),
            'falta': str(c.get('falta') or '')[:400],
            'esforco_sugerido': c.get('esforco_sugerido'),
            'motivo': str(c.get('motivo') or '')[:300],
        }
        for c in (autonomia or [])[:10] if isinstance(c, dict)
    ]
    passos = []

    nivel = plano.get('nivel', 1)
    passos.append('Esforço {}/5: {}.'.format(nivel, plano.get('explicacao') or esforco.get('explicacao', '')))
    passos.append('Profundidade do plano: {} ({}) fase(s): {}.'.format(
        plano.get('profundidade', 'padrao'),
        len(plano.get('fases') or []),
        ', '.join(plano.get('fases') or []) or '—',
    ))

    if pesquisa:
        fontes = pesquisa.get('total_fontes', 0)
        passos.append('Pesquisa: {} fonte(s) utilizável(is); motor {}.'.format(
            fontes, (pesquisa.get('diagnostico') or {}).get('motor_usado') or 'desconhecido'))
        if (pesquisa.get('diagnostico') or {}).get('renderizadas'):
            passos.append('O Chromium próprio foi necessário para renderizar {}.'.format(
                pesquisa['diagnostico']['renderizadas']))
        rodadas = int(pesquisa.get('rodadas') or pesquisa.get('total_rodadas') or 0)
        if rodadas:
            passos.append('Pesquisei em {} rodada(s), {} página(s), {} fonte(s); confiança {}.'.format(
                rodadas, pesquisa.get('paginas') or 0, fontes,
                pesquisa.get('confianca') or 'baixa'))
        for rodada in (pesquisa_rodadas or [])[:6]:
            if isinstance(rodada, dict):
                passos.append('Rodada {} · "{}": +{} fonte(s), lacunas: {}.'.format(
                    rodada.get('numero', '?'), str(rodada.get('consulta') or '')[:70],
                    rodada.get('novas_fontes', 0),
                    ', '.join(rodada.get('lacunas') or []) or 'nenhuma'))

    if orcamento:
        passos.append('Orçamento do esforço: {} rodada(s) de pesquisa, {} página(s), '
                      '{} fonte(s).'.format(orcamento.get('rodadas_pesquisa', 1),
                                            orcamento.get('max_paginas', 4),
                                            orcamento.get('max_fontes', 3)))
    for ajuste in reavaliacoes[:4]:
        passos.append('Autoavaliação de esforço: {}{}.'.format(
            'subiu para nível {}/5'.format(ajuste.get('nivel')) if ajuste.get('mudou')
            else 'mantido em nível {}/5'.format(ajuste.get('nivel')),
            (' — ' + '; '.join(ajuste.get('motivos') or [])) if ajuste.get('motivos') else ''))
    if passadas_ia:
        passos.append('Requisições ao modelo nesta resposta: {}.'.format(passadas_ia))
    if requisicoes:
        passos.append('Requisições registradas para auditoria: {}.'.format(len(requisicoes)))
    for ciclo in autonomia[:6]:
        passos.append('Autonomia ciclo {}: {} (certeza {}%; esforço sugerido {}/5).'.format(
            ciclo.get('numero', '?'),
            'pedido solucionado' if ciclo.get('solucionado') else
            'ainda faltava: ' + (ciclo.get('falta') or 'revisar'),
            ciclo.get('certeza', 0), ciclo.get('esforco_sugerido', '?')))
    if autonomia and not any(c.get('solucionado') for c in autonomia):
        passos.append('Autonomia: o pedido não foi declarado totalmente solucionado dentro do teto '
                      'de ciclos/tempo do esforço; a resposta diz o que ficou em aberto.')

    nav = navegador or {}
    quadros = nav.get('quadros') or []
    if quadros:
        passos.append('Chromium próprio abriu {} página(s) e registrou {} quadro(s).'.format(
            nav.get('paginas') or 1, len(quadros)))

    if rascunho:
        passos.append('Rascunho interno escrito ({} caracteres).'.format(len(rascunho)))
    elif erro_rascunho:
        passos.append('O rascunho interno falhou ({}); respondi em uma passada.'.format(erro_rascunho[:120]))
    else:
        passos.append('Sem rascunho interno: o nível não exigia segunda passada de raciocínio.')

    if auditoria_rascunho:
        passos.append('Auditoria do rascunho: rigor {}/100 — {}.'.format(
            auditoria_rascunho.get('pontuacao_rigor', 0),
            auditoria_rascunho.get('resumo') or auditoria_rascunho.get('veredito', '')))
        perguntas = auditoria_rascunho.get('perguntas_de_rethinking') or []
        if perguntas:
            passos.append('Perguntas de repensamento: ' + ' | '.join(perguntas[:3]))

    if comparacao:
        # O detalhe aparece em destaque próprio na interface; aqui só o resumo.
        passos.append('Repensamento: rigor {a} → {b} ({d:+d}).'.format(
            a=comparacao.get('antes', 0), b=comparacao.get('depois', 0),
            d=int(comparacao.get('delta', 0))))

    if auditoria_final:
        passos.append('Auditoria final da resposta: rigor {}/100 — {}.'.format(
            auditoria_final.get('pontuacao_rigor', 0),
            auditoria_final.get('resumo') or auditoria_final.get('veredito', '')))

    passos = [p for p in passos if str(p).strip()]

    thinking = {
        'nivel': nivel,
        'custo': plano.get('esforco', {}).get('custo', 'médio'),
        'intencao': plano.get('intencao'),
        'profundidade': plano.get('profundidade'),
        'manual': bool(plano.get('manual')),
        'orcamento': orcamento or {},
        'motivos': plano.get('motivos') or [],
        'fases': plano.get('fases') or [],
        'explicacao': plano.get('explicacao'),
        'rascunho': _limpar(rascunho) if rascunho else '',
        'houve_rascunho': bool(rascunho),
        'erro_rascunho': erro_rascunho or '',
        'auditoria_rascunho': _auditoria_enxuta(auditoria_rascunho),
        'auditoria_final': _auditoria_enxuta(auditoria_final),
        'comparacao': comparacao or None,
        'pesquisa_rodadas': [
            {
                'numero': r.get('numero'),
                'consulta': str(r.get('consulta') or '')[:160],
                'novas_fontes': r.get('novas_fontes', 0),
                'lacunas': (r.get('lacunas') or [])[:6],
                'segundos': r.get('segundos'),
            }
            for r in (pesquisa_rodadas or [])[:8] if isinstance(r, dict)
        ],
        'reavaliacoes_esforco': [
            {
                'nivel': a.get('nivel'),
                'nivel_anterior': a.get('nivel_anterior'),
                'mudou': a.get('mudou'),
                'motivos': (a.get('motivos') or [])[:4],
            }
            for a in reavaliacoes[:6]
        ],
        'passadas_ia': int(passadas_ia or 0),
        'recursos': recursos or {},
        'requisicoes': requisicoes,
        'autonomia': autonomia,
        'navegador': {
            'url': nav.get('url') or '',
            'consulta': nav.get('consulta') or '',
            'quadros': [
                {
                    'id': q.get('id'),
                    'url': q.get('url') or '',
                    'rotulo': q.get('rotulo') or '',
                    'quando': q.get('quando'),
                }
                for q in quadros[-8:]
                if q.get('id')
            ],
        } if quadros else {},
        'ciclos': ('2' if rascunho else ('1' if auditoria_final else '0')),
        'gerado_em': time.time(),
    }
    return {'thoughts': passos, 'thinking': thinking}


def _auditoria_enxuta(auditoria) -> dict:
    if not auditoria:
        return {}
    return {
        'pontuacao_rigor': auditoria.get('pontuacao_rigor', 0),
        'veredito': auditoria.get('veredito', ''),
        'resumo': auditoria.get('resumo', ''),
        'contagem_por_tipo': auditoria.get('contagem_por_tipo') or {},
        'perguntas': (auditoria.get('perguntas_de_rethinking') or [])[:5],
        'achados': [
            {
                'tipo': a.get('tipo'),
                'severidade': a.get('severidade'),
                'termo': a.get('termo'),
                'trecho': (a.get('trecho') or '')[:200],
            }
            for a in (auditoria.get('achados') or [])[:8]
        ],
    }


def resumo_auditoria(auditoria: dict) -> str:
    """Frase curta para usar no painel de registros."""
    if not auditoria:
        return ''
    return 'rigor {}/100 · {} achado(s)'.format(
        auditoria.get('pontuacao_rigor', 0), len(auditoria.get('achados') or []))


# ---------------------------------------------------------------------------
# Autoteste
# ---------------------------------------------------------------------------

def testar() -> dict:
    """Valida o planejamento sem gastar token nenhum."""
    simples = planejar('oi, tudo bem?')
    profundo = planejar(
        'pense bem: compare PostgreSQL e MySQL para 50 mil usuários, com riscos '
        'de migração, trade-offs de custo e recomendação final.')
    rascunho = (
        'Obviamente todos sempre preferem PostgreSQL, portanto isso prova que é melhor. '
        'A migração é definitiva e garantida.'
    )
    auditoria = auditar(rascunho, 'qual banco usar?')
    reescrita = (
        'A alternativa de manter MySQL tem custo de manutenção menor em alguns casos, '
        'por outro lado o PostgreSQL escala melhor em escrita concorrente. Segundo o '
        'relatório interno de março, ainda não temos o custo de treinamento medido, '
        'então minha confiança é média e isso continua em aberto.'
    )
    auditoria2 = auditar(reescrita, 'qual banco usar?')
    comparacao = raciocinio_estruturado.comparar_auditorias(auditoria, auditoria2)
    meta = montar_meta(profundo, auditoria_final=auditoria2,
                       rascunho=rascunho, auditoria_rascunho=auditoria,
                       comparacao=comparacao,
                       pesquisa={'total_fontes': 5, 'rodadas': 2, 'paginas': 8,
                                 'confianca': 'alta'},
                       pesquisa_rodadas=[{'numero': 1, 'consulta': 'teste', 'novas_fontes': 5,
                                          'lacunas': [], 'segundos': 1.2}],
                       passadas_ia=3)
    fixo = planejar('compare opções e riscos para decidir', modo='2')
    ajuste = reavaliar(planejar('Explique como funciona o TCP.'), 
                       {'fontes': 1, 'lacunas': ['apenas uma fonte utilizável'],
                        'confianca': 'baixa'})
    return {
        'ok': (simples['nivel'] == 1
               and profundo['nivel'] >= 4
               and comparacao['tendencia'] == 'melhorou'
               and meta['thinking']['houve_rascunho'] is True
               and meta['thinking']['orcamento']['rodadas_pesquisa'] >= 1
               and fixo['manual'] is True and fixo['nivel'] == 2
               and ajuste['continuar_pesquisa'] is True
               and len(meta['thoughts']) >= 4),
        'nivel_simples': simples['nivel'],
        'nivel_profundo': profundo['nivel'],
        'rigor_antes': auditoria['pontuacao_rigor'],
        'rigor_depois': auditoria2['pontuacao_rigor'],
        'passos': len(meta['thoughts']),
        'manual': fixo['nivel'],
        'autoavaliacao': ajuste,
    }


if __name__ == '__main__':
    import json
    print(json.dumps(testar(), ensure_ascii=False, indent=2))
