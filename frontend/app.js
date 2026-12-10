const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];

/* O endereço da API vem do próprio servidor que entrega esta página, via
   /art-config.js. Assim o mesmo site funciona no PC (127.0.0.1) e em outro
   aparelho da rede (http://192.168.x.x:8766), sem endereço fixo no código. */
const ART_BOOT = window.__ART_BOOT__ || {};
const API_BASE = ART_BOOT.apiBase || (() => {
  const host = window.location.hostname || '127.0.0.1';
  const proto = window.location.protocol === 'https:' ? 'https' : 'http';
  return `${proto}://${host}:8765`;
})();
const CODIGO_CHAVE = 'art-codigo-acesso';
let codigoAcesso = localStorage.getItem(CODIGO_CHAVE) || '';
let pedindoCodigo = false;
let semAcesso = false;

let state = {
  messages: [],
  memories: [],
  config: {},
  prompts: {},
  catalog: {},
  active_jobs: [],
  conversations: [],
  conversation_id: null,
  conversa: null,
  recursos: {},
  permissoes: []
};
let isSending = false;
let activeRecognition = null;
let speakingButton = null;
let currentPage = 'chat';
const trackedJobs = new Map();
let jobPollTimer = null;
let conversasAssinatura = '';
let configFormDirty = false;
let configSaveTimer = null;
let pendingVoiceTranscript = '';
let pendingAttachments = [];
let workspaceData = null;
let anexoUploadando = 0;

const defaults = {
  OpenAI: 'https://api.openai.com/v1',
  DeepSeek: 'https://api.deepseek.com',
  'Google Gemini': 'https://generativelanguage.googleapis.com/v1beta/openai',
  OpenRouter: 'https://openrouter.ai/api/v1',
  Groq: 'https://api.groq.com/openai/v1',
  Mistral: 'https://api.mistral.ai/openai/v1',
  xAI: 'https://api.x.ai/v1',
  'Together AI': 'https://api.together.xyz/v1',
  Ollama: 'http://localhost:11434/v1'
};

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function showToast(message, type = 'info') {
  const container = $('#toastContainer');
  if (!container) return;
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transform = 'translateY(4px)';
    el.style.transition = 'opacity 0.2s, transform 0.2s';
    setTimeout(() => el.remove(), 220);
  }, 3200);
}

function askConfirm(title, message, confirmLabel = 'Confirmar') {
  const modal = $('#confirmModal');
  if (!modal || typeof modal.showModal !== 'function') {
    return Promise.resolve(window.confirm(message));
  }
  $('#confirmTitle').textContent = title;
  $('#confirmMessage').textContent = message;
  $('#acceptConfirmBtn').textContent = confirmLabel;
  return new Promise(resolve => {
    let settled = false;
    const finish = ok => {
      if (settled) return;
      settled = true;
      modal.close();
      resolve(ok);
    };
    $('#acceptConfirmBtn').onclick = () => finish(true);
    $('#cancelConfirmBtn').onclick = () => finish(false);
    $('#closeConfirmModal').onclick = () => finish(false);
    modal.oncancel = e => { e.preventDefault(); finish(false); };
    modal.onclick = e => { if (e.target === modal) finish(false); };
    modal.showModal();
  });
}

async function reportClientError(message, stack = '') {
  try {
    await fetch(API_BASE + '/api/client-error', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: String(message).slice(0, 1800),
        stack: String(stack).slice(0, 5000)
      })
    });
  } catch { }
}

async function api(path, opts = {}) {
  const cabecalhos = { 'Content-Type': 'application/json' };
  if (codigoAcesso) cabecalhos['X-Art-Codigo'] = codigoAcesso;
  try {
    const r = await fetch(API_BASE + path, {
      ...opts,
      headers: { ...cabecalhos, ...(opts.headers || {}) }
    });
    let d;
    try {
      d = await r.json();
    } catch {
      d = { error: `Resposta inválida (${r.status})` };
    }
    if (d && d.requer_codigo) {
      semAcesso = true;
      pedirCodigoDeAcesso(d);
      const e = Error(d.error || 'Código de acesso necessário.');
      e.requerCodigo = true;
      throw e;
    }
    if (!r.ok || d.error) {
      const e = Error(d.error || 'Falha na solicitação');
      e.serverLogged = r.status >= 500;
      throw e;
    }
    semAcesso = false;
    return d;
  } catch (e) {
    if (!e.requerCodigo && !e.serverLogged && path !== '/api/client-error' && path !== '/api/log') {
      reportClientError(`${path}: ${e.message}`, e.stack);
    }
    if (!e.requerCodigo && path !== '/api/client-error' && path !== '/api/log') refreshErrorCount();
    throw e;
  }
}

function formatInlineMarkdown(escapedLine) {
  let out = escapedLine;
  const codeTokens = [];
  out = out.replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  out = out.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, (_, pre, url) => {
    return `${pre}<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`;
  });
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');

  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || '');
  return out;
}

function renderMarkdown(raw) {
  const text = String(raw || '').replace(/\r\n/g, '\n');
  const blocks = [];
  const tokenPrefix = '\u0000BLK';

  const withoutCode = text.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = blocks.length;
    const label = esc(lang || 'código');
    const cleanCode = esc(code.replace(/\n$/, ''));
    blocks.push(
      `<div class="code-block"><div class="code-head"><span>${label}</span><button type="button" class="copy-code">Copiar</button></div><pre><code>${cleanCode}</code></pre></div>`
    );
    return `\n${tokenPrefix}${idx}\u0000\n`;
  });

  const lines = withoutCode.split('\n');
  const htmlParts = [];
  let inUl = false;
  let inOl = false;

  const closeLists = () => {
    if (inUl) { htmlParts.push('</ul>'); inUl = false; }
    if (inOl) { htmlParts.push('</ol>'); inOl = false; }
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    const blockMatch = trimmed.match(/^\u0000BLK(\d+)\u0000$/);
    if (blockMatch) {
      closeLists();
      htmlParts.push(blocks[Number(blockMatch[1])] || '');
      continue;
    }
    if (!trimmed) {
      closeLists();
      continue;
    }
    const heading = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (heading) {
      closeLists();
      const level = heading[1].length;
      htmlParts.push(`<h${level}>${formatInlineMarkdown(esc(heading[2]))}</h${level}>`);
      continue;
    }
    const quote = trimmed.match(/^>\s?(.*)$/);
    if (quote) {
      closeLists();
      htmlParts.push(`<blockquote>${formatInlineMarkdown(esc(quote[1]))}</blockquote>`);
      continue;
    }
    const ul = trimmed.match(/^[-*•]\s+(.+)$/);
    if (ul) {
      if (inOl) { htmlParts.push('</ol>'); inOl = false; }
      if (!inUl) { htmlParts.push('<ul>'); inUl = true; }
      htmlParts.push(`<li>${formatInlineMarkdown(esc(ul[1]))}</li>`);
      continue;
    }
    const ol = trimmed.match(/^\d+\.\s+(.+)$/);
    if (ol) {
      if (inUl) { htmlParts.push('</ul>'); inUl = false; }
      if (!inOl) { htmlParts.push('<ol>'); inOl = true; }
      htmlParts.push(`<li>${formatInlineMarkdown(esc(ol[1]))}</li>`);
      continue;
    }
    closeLists();
    htmlParts.push(`<p>${formatInlineMarkdown(esc(trimmed))}</p>`);
  }
  closeLists();
  return htmlParts.join('');
}

function thinkBadge(label, tone = '') {
  return `<span class="think-badge ${tone}">${esc(label)}</span>`;
}

function rigorTone(pontuacao) {
  if (typeof pontuacao !== 'number') return '';
  if (pontuacao >= 75) return 'ok';
  if (pontuacao >= 55) return 'warn';
  return 'bad';
}

/* Barra "Pensamento": mostra o esforço decidido, o rascunho interno REAL do
   modelo (quando existiu), a auditoria heurística e as perguntas de repensamento. */
function renderThinkingBlock(thinking, thoughts) {
  const t = thinking || null;
  const passos = Array.isArray(thoughts) ? thoughts : [];
  if (!t && !passos.length) return '';

  const badges = [];
  if (t?.nivel) badges.push(thinkBadge(`esforço ${t.nivel}/5`));
  if (t?.profundidade) badges.push(thinkBadge(t.profundidade));
  if (t?.ciclos) badges.push(thinkBadge(t.ciclos === '2' ? 'pensou e repensou' : '1 ciclo'));
  const rigor = t?.auditoria_final?.pontuacao_rigor;
  if (typeof rigor === 'number') badges.push(thinkBadge(`rigor ${rigor}/100`, rigorTone(rigor)));

  // Orçamento de pesquisa decidido pelo esforço (rodadas / páginas).
  const orcamento = t?.orcamento && typeof t.orcamento === 'object' ? t.orcamento : null;
  if (orcamento) {
    const partes = [];
    const rodadasOrc = Number(orcamento.rodadas);
    if (Number.isFinite(rodadasOrc)) partes.push(`${rodadasOrc} rodada${rodadasOrc === 1 ? '' : 's'}`);
    const paginasOrc = Number(orcamento.max_paginas ?? orcamento.paginas);
    if (Number.isFinite(paginasOrc)) partes.push(`${paginasOrc} página${paginasOrc === 1 ? '' : 's'}`);
    if (partes.length) badges.push(thinkBadge(`orçamento: ${partes.join(' · ')}`));
  }
  const rodadasPesquisa = Array.isArray(t?.pesquisa_rodadas) ? t.pesquisa_rodadas.filter(Boolean) : [];
  if (rodadasPesquisa.length) {
    badges.push(thinkBadge(`pesquisa em ${rodadasPesquisa.length} rodada${rodadasPesquisa.length === 1 ? '' : 's'}`, 'ok'));
  }
  const autonomia = Array.isArray(t?.autonomia) ? t.autonomia.filter(Boolean) : [];
  const requisicoes = Array.isArray(t?.requisicoes) ? t.requisicoes.filter(Boolean) : [];
  if (autonomia.length) {
    const resolvido = autonomia.some(c => c.solucionado);
    badges.push(thinkBadge(
      `autonomia: ${autonomia.length} ciclo${autonomia.length === 1 ? '' : 's'}${resolvido ? ' · resolvido' : ''}`,
      resolvido ? 'ok' : 'warn'
    ));
  }
  if (requisicoes.length) badges.push(thinkBadge(`${requisicoes.length} requisições`));

  const auditoriaRascunho = t?.auditoria_rascunho || null;
  const auditoriaFinal = t?.auditoria_final || null;
  const comparacao = t?.comparacao || null;

  const perguntas = [...new Set([
    ...(auditoriaRascunho?.perguntas || []),
    ...(auditoriaFinal?.perguntas || []),
  ])].slice(0, 6);

  const achados = (auditoriaFinal?.achados || []).filter(a => a && (a.tipo || a.trecho)).slice(0, 6);

  const rascunhoHtml = t?.rascunho
    ? `<details class="think-draft">
         <summary>Rascunho interno real do modelo</summary>
         <pre class="think-draft-text">${esc(t.rascunho)}</pre>
       </details>`
    : '';

  const comparacaoHtml = comparacao?.justificativa
    ? `<p class="think-compare ${rigorTone(comparacao.depois)}">${esc(comparacao.justificativa)}</p>`
    : '';

  const achadosHtml = achados.length
    ? `<div class="think-audit">
         <b>Achados da auditoria</b>
         <ul>${achados.map(a => `<li><span class="think-sev ${esc(a.severidade || '')}">${esc(a.severidade || 'nota')}</span> ${esc(a.tipo || '')}${a.trecho ? `: “${esc(a.trecho.slice(0, 160))}”` : ''}</li>`).join('')}</ul>
       </div>`
    : '';

  const perguntasHtml = perguntas.length
    ? `<div class="think-questions">
         <b>Perguntas de repensamento</b>
         <ol>${perguntas.map(p => `<li>${esc(p)}</li>`).join('')}</ol>
       </div>`
    : '';

  const passosHtml = passos.length
    ? `<ul class="meta-actions think-steps">${passos.map(step => `<li><strong>•</strong><span>${esc(step)}</span></li>`).join('')}</ul>`
    : '';

  const rodadasHtml = rodadasPesquisa.length
    ? `<div class="think-rodadas"><b>Rodadas de pesquisa</b><ol>${rodadasPesquisa.map(rodada => {
      if (typeof rodada === 'string') return `<li>${esc(rodada)}</li>`;
      const partes = [];
      if (rodada?.consulta) partes.push(`“${esc(rodada.consulta)}”`);
      if (rodada?.novas_fontes != null) partes.push(`${esc(String(rodada.novas_fontes))} novas fontes`);
      if (rodada?.total_fontes != null) partes.push(`total ${esc(String(rodada.total_fontes))}`);
      if (rodada?.segundos != null) partes.push(`${esc(String(Math.round(Number(rodada.segundos) || 0)))}s`);
      return `<li>${partes.join(' · ') || 'rodada'}</li>`;
    }).join('')}</ol></div>`
    : '';

  const autonomiaHtml = autonomia.length
    ? `<div class="think-autonomia">
         <b>Autonomia de continuidade</b>
         <ol>${autonomia.map(ciclo => `
           <li>
             <span class="think-badge ${ciclo.solucionado ? 'ok' : 'warn'}">${ciclo.solucionado ? 'solucionado' : 'continuou'}</span>
             <small>nível ${esc(String(ciclo.nivel ?? '?'))}/5</small>
             ${ciclo.certeza != null ? `<small>certeza ${esc(String(ciclo.certeza))}%</small>` : ''}
             ${ciclo.esforco_sugerido != null ? `<small>esforço sugerido ${esc(String(ciclo.esforco_sugerido))}/5</small>` : ''}
             ${ciclo.falta ? `<div class="think-autonomia-falta">Faltava: ${esc(ciclo.falta)}</div>` : ''}
             ${ciclo.motivo ? `<div class="think-autonomia-motivo">${esc(ciclo.motivo)}</div>` : ''}
           </li>`).join('')}</ol>
       </div>`
    : '';

  /* Todas as requisições do programa e as respostas da IA, aninhadas dentro do
     próprio "Pensamento": o usuário vê exatamente o que foi pedido e o que veio. */
  const requisicoesHtml = requisicoes.length
    ? `<details class="req-block">
         <summary><span class="meta-arrow">›</span> Requisições (${requisicoes.length})</summary>
         <div class="req-list">
           ${requisicoes.map(r => `
             <details class="req-item">
               <summary>
                 <span class="req-tipo">${esc(r.tipo || 'requisição')}</span>
                 ${r.segundos != null ? `<span class="req-tempo">${esc(Number(r.segundos).toFixed(2))}s</span>` : ''}
                 ${r.erro ? '<span class="think-badge bad">erro</span>' : ''}
               </summary>
               <div class="req-body">
                 <b>Pedido</b>
                 <pre class="req-pre">${esc(r.descricao || '')}</pre>
                 ${r.erro
                   ? `<b>Erro</b><pre class="req-pre req-erro">${esc(r.erro)}</pre>`
                   : `<b>Resposta da IA</b><pre class="req-pre">${esc(r.resposta || '')}</pre>`}
               </div>
             </details>`).join('')}
         </div>
       </details>`
    : '';

  return `
    <details class="bubble-meta think-block">
      <summary><span class="meta-arrow">›</span> Pensamento ${badges.join('')}</summary>
      <div class="meta-body">
        ${t?.explicacao ? `<p class="meta-summary">${esc(t.explicacao)}</p>` : ''}
        ${passosHtml}
        ${requisicoesHtml}
        ${rodadasHtml}
        ${autonomiaHtml}
        ${comparacaoHtml}
        ${rascunhoHtml}
        ${achadosHtml}
        ${perguntasHtml}
      </div>
    </details>`;
}

function confiancaTone(confianca) {
  const c = String(confianca || '').toLowerCase();
  if (['alta', 'high', 'muito alta', 'excelente'].includes(c)) return 'ok';
  if (['media', 'média', 'medium', 'moderada'].includes(c)) return 'warn';
  if (c) return 'bad';
  return '';
}

function renderPesquisaResumo(pesquisa) {
  const p = pesquisa && typeof pesquisa === 'object' ? pesquisa : null;
  if (!p) return '';
  const badges = [];
  if (p.rodadas != null) badges.push(thinkBadge(`${p.rodadas} rodada${Number(p.rodadas) === 1 ? '' : 's'}`));
  if (p.paginas != null) badges.push(thinkBadge(`${p.paginas} página${Number(p.paginas) === 1 ? '' : 's'}`));
  if (p.total_fontes != null) {
    badges.push(thinkBadge(`${p.total_fontes} fonte${Number(p.total_fontes) === 1 ? '' : 's'}`));
  }
  if (p.confianca) badges.push(thinkBadge(`confiança ${p.confianca}`, confiancaTone(p.confianca)));
  const lacunas = Array.isArray(p.lacunas) ? p.lacunas.filter(Boolean) : [];
  if (lacunas.length) badges.push(thinkBadge(`${lacunas.length} lacuna${lacunas.length === 1 ? '' : 's'}`, 'warn'));
  if (!badges.length) return '';
  return `
    <div class="pesquisa-resumo">
      <span class="pesquisa-resumo-title">Pesquisa</span>
      <div class="pesquisa-resumo-badges">${badges.join('')}</div>
      ${lacunas.length ? `<p class="pesquisa-lacunas">Lacunas: ${esc(lacunas.slice(0, 4).join(' · '))}</p>` : ''}
    </div>`;
}

function renderMetaBlock(meta) {
  const hasActions = Boolean(meta?.actions && meta.actions.length);
  const hasSources = Boolean(meta?.sources && meta.sources.length);
  const hasThoughts = Boolean((meta?.thoughts && meta.thoughts.length) || meta?.thinking);
  const hasPesquisa = Boolean(meta?.pesquisa && typeof meta.pesquisa === 'object');
  if (!meta || (!meta.summary && !hasSources && !hasActions && !hasThoughts && !hasPesquisa)) return '';

  const blocks = [];
  if (hasPesquisa) blocks.push(renderPesquisaResumo(meta.pesquisa));

  if (meta.summary || hasActions) {
    const actionsHtml = hasActions
      ? `<ul class="meta-actions">${meta.actions.map(act => `
          <li class="${act.ok ? 'action-ok' : 'action-err'}">
            <strong>${act.ok ? '✓' : '✕'}</strong>
            <span>${esc(act.detail || act.type)}</span>
          </li>`).join('')}</ul>`
      : '';
    const actionTag = hasActions ? ` (${meta.actions.length} ${meta.actions.length === 1 ? 'ação' : 'ações'})` : '';
    blocks.push(`
      <details class="bubble-meta"${hasActions ? ' open' : ''}>
        <summary><span class="meta-arrow">›</span> Contexto &amp; ações${actionTag}</summary>
        <div class="meta-body">
          ${meta.summary ? `<p class="meta-summary">${esc(meta.summary)}</p>` : ''}
          ${actionsHtml}
        </div>
      </details>`);
  }

  blocks.push(renderThinkingBlock(meta.thinking, meta.thoughts));

  // O navegador fica FORA do bloco recolhido: sempre visível quando foi usado.
  if (meta.thinking?.navegador?.quadros?.length) {
    blocks.push(`
      <div class="bubble-nav">
        <span class="bubble-nav-title">Navegador do Art</span>
        ${renderMiniNavegador(meta.thinking.navegador, { ativo: false })}
      </div>`);
  }

  if (hasSources) {
    blocks.push(`
      <details class="bubble-meta">
        <summary><span class="meta-arrow">›</span> Páginas consultadas (${meta.sources.length})</summary>
        <div class="meta-body">
          <ul class="meta-sources">${meta.sources.map(src => `
            <li>
              <a href="${esc(src.url)}" target="_blank" rel="noopener noreferrer">${esc(src.title || src.url)}</a>
              ${src.error ? `<small>Aviso: ${esc(src.error)}</small>` : `<small>${esc((src.content || '').slice(0, 180))}${(src.content || '').length > 180 ? '…' : ''}</small>`}
            </li>`).join('')}</ul>
        </div>
      </details>`);
  }

  return blocks.filter(Boolean).join('');
}

/* ---------------- Interface rica gerada pela IA (meta.ui) ---------------- */
const artUiModals = new Map();

function artUiComponentes(ui) {
  if (!ui) return [];
  const lista = Array.isArray(ui) ? ui : (Array.isArray(ui.components) ? ui.components : []);
  return lista.filter(c => c && typeof c === 'object' && c.type);
}

function artUiAcaoAttr(action) {
  if (!action || typeof action !== 'object') return '';
  try {
    return esc(JSON.stringify(action));
  } catch {
    return '';
  }
}

function artUiEstilo(style) {
  const s = String(style || '').toLowerCase();
  return ['primary', 'danger', 'secondary'].includes(s) ? s : 'secondary';
}

function artUiBotoesHtml(items) {
  if (!Array.isArray(items) || !items.length) return '';
  return `<div class="art-ui-buttons">${items.filter(Boolean).map(item => {
    const action = artUiAcaoAttr(item.action);
    if (!action) return '';
    return `<button type="button" class="art-ui-btn ${artUiEstilo(item.style)}" data-art-action="${action}">${esc(item.label || 'Ação')}</button>`;
  }).join('')}</div>`;
}

/* Renderiza um bloco meta.ui dentro do balão. Todo texto do modelo passa por
   esc(): nada de HTML cru vindo da IA. */
function renderArtUi(ui, messageId = '') {
  const componentes = artUiComponentes(ui);
  if (!componentes.length) return '';
  const partes = [];
  for (const comp of componentes) {
    const tipo = String(comp.type || '').toLowerCase();
    if (tipo === 'buttons') {
      partes.push(`
        <div class="art-ui-component art-ui-buttons-block"${messageId ? ` data-message-id="${esc(String(messageId))}"` : ''}>
          ${comp.title ? `<p class="art-ui-title">${esc(comp.title)}</p>` : ''}
          ${artUiBotoesHtml(comp.items)}
        </div>`);
    } else if (tipo === 'card') {
      const tone = ['ok', 'warn', 'bad', 'info'].includes(String(comp.tone || '').toLowerCase())
        ? String(comp.tone).toLowerCase() : 'info';
      const items = Array.isArray(comp.items) ? comp.items.filter(x => x != null && x !== '') : [];
      partes.push(`
        <div class="art-ui-component art-ui-card tone-${tone}">
          <div class="art-ui-card-head">
            <div>
              ${comp.title ? `<b>${esc(comp.title)}</b>` : ''}
              ${comp.subtitle ? `<small>${esc(comp.subtitle)}</small>` : ''}
            </div>
            ${comp.badge ? `<span class="art-ui-badge">${esc(comp.badge)}</span>` : ''}
          </div>
          ${comp.text ? `<p class="art-ui-card-text">${esc(comp.text)}</p>` : ''}
          ${items.length ? `<ul class="art-ui-card-items">${items.map(i => `<li>${esc(i)}</li>`).join('')}</ul>` : ''}
        </div>`);
    } else if (tipo === 'choices') {
      partes.push(`
        <div class="art-ui-component art-ui-choices">
          ${comp.title ? `<p class="art-ui-title">${esc(comp.title)}</p>` : ''}
          ${artUiBotoesHtml((Array.isArray(comp.items) ? comp.items : []).map(item => ({
            label: item?.label,
            style: item?.style || 'secondary',
            action: item?.action
          })))}
        </div>`);
    } else if (tipo === 'progress') {
      let valor = Number(comp.value);
      if (!Number.isFinite(valor)) valor = 0;
      const pct = Math.max(0, Math.min(100, valor <= 1 ? valor * 100 : valor));
      partes.push(`
        <div class="art-ui-component art-ui-progress">
          <div class="art-ui-progress-head">
            <span>${esc(comp.label || 'Progresso')}</span>
            <b>${Math.round(pct)}%</b>
          </div>
          <div class="art-ui-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100"
            aria-valuenow="${Math.round(pct)}" aria-label="${esc(comp.label || 'Progresso')}">
            <i style="width:${pct.toFixed(1)}%"></i>
          </div>
        </div>`);
    } else if (tipo === 'table') {
      const head = Array.isArray(comp.head) ? comp.head : [];
      const rows = Array.isArray(comp.rows) ? comp.rows : [];
      partes.push(`
        <div class="art-ui-component art-ui-table-wrap">
          <table class="art-ui-table">
            ${head.length ? `<thead><tr>${head.map(h => `<th>${esc(h)}</th>`).join('')}</tr></thead>` : ''}
            <tbody>${rows.map(row => `<tr>${(Array.isArray(row) ? row : [row]).map(cel => `<td>${esc(cel)}</td>`).join('')}</tr>`).join('')}</tbody>
          </table>
        </div>`);
    } else if (tipo === 'divider') {
      partes.push('<hr class="art-ui-divider">');
    } else if (tipo === 'modal') {
      // O modal não aparece no balão: fica registrado e é aberto por ação.
      if (comp.id != null) artUiModals.set(String(comp.id), comp);
    }
  }
  const html = partes.filter(Boolean).join('');
  return html ? `<div class="art-ui">${html}</div>` : '';
}

function valoresCamposArtUi() {
  const campos = $$('#artUiModalFields [data-art-field]');
  return campos
    .map(el => {
      const rotulo = el.dataset.artFieldLabel || el.dataset.artField || '';
      const valor = el.value;
      return valor ? `**${rotulo}:** ${valor}` : '';
    })
    .filter(Boolean)
    .join('\n');
}

async function copiarTexto(texto) {
  const valor = String(texto ?? '');
  if (!valor) return;
  try {
    await navigator.clipboard.writeText(valor);
    showToast('Copiado.', 'success');
  } catch {
    showToast('Não foi possível copiar.', 'error');
  }
}

function abrirLinkSeguro(url) {
  let alvo;
  try {
    alvo = new URL(String(url));
  } catch {
    showToast('Link inválido.', 'error');
    return;
  }
  if (!['http:', 'https:'].includes(alvo.protocol)) {
    showToast('Link não permitido.', 'error');
    return;
  }
  window.open(alvo.href, '_blank', 'noopener,noreferrer');
}

async function executarArtUiAction(actionBruta) {
  let action;
  try {
    action = JSON.parse(actionBruta);
  } catch {
    return;
  }
  if (!action || typeof action !== 'object') return;
  const tipo = String(action.type || action.tipo || '').toLowerCase();
  const valor = action.value ?? action.valor ?? '';
  if (tipo === 'message') {
    const extras = valoresCamposArtUi();
    const texto = extras ? `${valor}\n\n${extras}` : String(valor || '');
    if (!texto.trim()) return;
    fecharArtUiModal();
    await enviarMensagem(texto);
  } else if (tipo === 'link') {
    abrirLinkSeguro(valor);
  } else if (tipo === 'copy') {
    await copiarTexto(valor);
  } else if (tipo === 'modal') {
    abrirArtUiModal(valor);
  }
}

function abrirArtUiModal(id) {
  const modal = $('#artUiModal');
  const comp = artUiModals.get(String(id));
  if (!modal || !comp) {
    showToast('Este painel não está mais disponível.', 'error');
    return;
  }
  $('#artUiModalTitle').textContent = comp.title || 'Detalhes';
  const texto = $('#artUiModalText');
  if (texto) {
    texto.textContent = comp.text || '';
    texto.classList.toggle('hidden', !comp.text);
  }
  const corpo = $('#artUiModalBody');
  if (corpo) {
    const extras = [];
    const badge = comp.badge ? `<span class="art-ui-badge">${esc(comp.badge)}</span>` : '';
    const itens = Array.isArray(comp.items) ? comp.items : [];
    if (badge) extras.push(`<div class="art-ui-badge-row">${badge}</div>`);
    if (itens.length) {
      extras.push(`<ul class="art-ui-card-items">${itens.map(i => `<li>${esc(i)}</li>`).join('')}</ul>`);
    }
    corpo.innerHTML = extras.join('');
    corpo.classList.toggle('hidden', !extras.length);
  }
  const campos = $('#artUiModalFields');
  if (campos) {
    const lista = Array.isArray(comp.fields) ? comp.fields : [];
    campos.innerHTML = lista.filter(f => f && f.name).map(f => {
      const nome = esc(f.name);
      const label = esc(f.label || f.name);
      const tipo = String(f.type || 'text').toLowerCase();
      if (tipo === 'textarea') {
        return `<label class="art-ui-field"><span>${label}</span>
          <textarea data-art-field="${nome}" data-art-field-label="${label}" rows="3"></textarea></label>`;
      }
      if (tipo === 'select') {
        const opcoes = Array.isArray(f.options) ? f.options : [];
        return `<label class="art-ui-field"><span>${label}</span>
          <select data-art-field="${nome}" data-art-field-label="${label}">${opcoes.map(o => `<option>${esc(o)}</option>`).join('')}</select></label>`;
      }
      return `<label class="art-ui-field"><span>${label}</span>
        <input type="text" data-art-field="${nome}" data-art-field-label="${label}"></label>`;
    }).join('');
    campos.classList.toggle('hidden', !lista.length);
  }
  const footer = $('#artUiModalFooter');
  if (footer) {
    const botoes = Array.isArray(comp.buttons) ? comp.buttons : [];
    footer.innerHTML = `${botoes.map(b => {
      const action = artUiAcaoAttr(b?.action);
      if (!action) return '';
      return `<button type="button" class="art-ui-btn ${artUiEstilo(b.style)}" data-art-action="${action}">${esc(b.label || 'Ação')}</button>`;
    }).join('')}<button type="button" class="secondary" data-art-ui-close="1">Fechar</button>`;
  }
  if (!modal.open && typeof modal.showModal === 'function') modal.showModal();
}

function fecharArtUiModal() {
  const modal = $('#artUiModal');
  if (modal?.open) modal.close();
}

function renderMessageBubble(m) {
  if (m.role === 'user') {
    const voiceMeta = m.meta?.voice
      ? `<details class="bubble-meta"><summary><span class="meta-arrow">›</span> Áudio ouvido de você</summary><div class="meta-body"><p class="meta-summary">${esc(m.meta.voice)}</p></div></details>`
      : '';
    const anexos = Array.isArray(m.meta?.anexos) ? m.meta.anexos.filter(Boolean) : [];
    const anexosHtml = anexos.length
      ? `<div class="bubble-anexos">${anexos.map(a => `
          <a class="bubble-anexo${a.extraido === false ? ' falhou' : ''}"
            href="${esc(API_BASE + '/api/anexos/' + a.id + '/arquivo')}" target="_blank"
            rel="noopener noreferrer"
            title="${esc(a.erro || (a.extraido === false ? 'Sem texto extraível' : 'Baixar arquivo original'))}">
            <span class="bubble-anexo-icone">📄</span>
            <span class="bubble-anexo-nome">${esc(a.nome || 'arquivo')}</span>
            <span class="bubble-anexo-meta">${a.chars ? esc(String(a.chars)) + ' caracteres' : (a.extraido === false ? 'sem texto' : '')}</span>
          </a>`).join('')}</div>`
      : '';
    return `<div class="bubble user">${esc(m.content)}${anexosHtml}${voiceMeta}</div>`;
  }
  return `
    <div class="bubble assistant">
      <div class="bubble-body">${renderMarkdown(m.content)}</div>
      ${renderArtUi(m.meta?.ui, m.id)}
      ${renderMetaBlock(m.meta)}
      <div class="bubble-actions">
        <button type="button" class="bubble-action-btn copy-msg" title="Copiar resposta" aria-label="Copiar resposta">
          <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
          <span>Copiar</span>
        </button>
        <button type="button" class="bubble-action-btn speak" title="Ouvir resposta" aria-label="Ouvir resposta">
          <svg viewBox="0 0 24 24" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>
          <span>Ouvir</span>
        </button>
      </div>
    </div>`;
}

function renderMemories() {
  const q = ($('#memorySearch')?.value || '').trim().toLowerCase();
  const memories = state.memories || [];
  const filtered = q ? memories.filter(m => m.content.toLowerCase().includes(q)) : memories;
  $('#memoryList').innerHTML = filtered.length
    ? filtered.map(m => `<div class="memory-item"><span>${esc(m.content)}</span><button type="button" class="delete" data-id="${m.id}" title="Excluir" aria-label="Excluir memória">×</button></div>`).join('')
    : `<div class="empty-state">${memories.length ? 'Nenhuma memória corresponde ao filtro.' : 'Nenhuma memória salva ainda. Adicione uma informação útil acima.'}</div>`;
  $('#memoryCount').textContent = `${memories.length} ${memories.length === 1 ? 'item' : 'itens'}`;
}

let activeCatalogItem = null;
let showCatalogRaw = false;

function openCatalogModal(kind, name) {
  const modal = $('#catalogModal');
  if (!modal) return;
  const skills = state.catalog?.skills || [];
  const apis = state.catalog?.apis || [];
  const apiByName = new Map(apis.map(a => [a.name, a]));
  const skillByName = new Map(skills.map(s => [s.name, s]));

  const item = kind === 'skill' ? skillByName.get(name) : apiByName.get(name);
  if (!item) {
    showToast(`${kind === 'skill' ? 'Skill' : 'API'} "${name}" não encontrada no catálogo.`, 'error');
    return;
  }

  activeCatalogItem = { kind, item };
  showCatalogRaw = false;

  $('#catalogModalEyebrow').textContent = kind === 'skill' ? 'SKILL' : 'API INTERNA';
  $('#catalogModalTitle').textContent = kind === 'skill' ? (item.title || item.name) : item.name;
  $('#catalogModalBadge').textContent = kind === 'skill' ? 'Skill' : (item.native ? 'Nativa' : 'Local');

  const when = item.updated
    ? new Date(item.updated * 1000).toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' })
    : '';
  $('#catalogModalMeta').innerHTML = [
    item.path ? `<span>Arquivo: <code>${esc(item.path)}</code></span>` : '',
    item.lines != null ? `<span>${item.lines} ${item.lines === 1 ? 'linha' : 'linhas'}</span>` : '',
    when ? `<span>Atualizado: ${esc(when)}</span>` : ''
  ].filter(Boolean).join('');

  const linksEl = $('#catalogModalLinks');
  if (kind === 'skill' && item.linked_apis && item.linked_apis.length) {
    linksEl.innerHTML = `<strong>APIs referenciadas:</strong>` + item.linked_apis.map(apiName => {
      const exists = apiByName.has(apiName);
      return `<button type="button" class="api-ref-chip${exists ? '' : ' missing'}" data-open-kind="api" data-open-name="${esc(apiName)}" title="${exists ? 'Abrir detalhes da API' : 'API referenciada ainda não criada'}">@api:${esc(apiName)}</button>`;
    }).join('');
    linksEl.classList.remove('hidden');
  } else if (kind === 'api' && item.used_by && item.used_by.length) {
    linksEl.innerHTML = `<strong>Usada pelas skills:</strong>` + item.used_by.map(skillName =>
      `<button type="button" class="api-ref-chip" data-open-kind="skill" data-open-name="${esc(skillName)}" title="Abrir detalhes da Skill">${esc(skillName)}</button>`
    ).join('');
    linksEl.classList.remove('hidden');
  } else {
    linksEl.innerHTML = '';
    linksEl.classList.add('hidden');
  }

  const fnEl = $('#catalogModalFunctions');
  if (kind === 'api') {
    const blocks = [];
    if (item.api_prompt) {
      const ap = item.api_prompt;
      blocks.push(
        `<div class="catalog-fn-item"><code>Prompt auto-injetado (API_PROMPT)</code>` +
        `<p><strong>Rascunho:</strong> ${esc(ap.rascunho)}</p>` +
        `<p><strong>Como ativar:</strong> ${esc(ap.como_ativar)}</p>` +
        `<p><strong>Resposta:</strong> ${esc(ap.formato_resposta)}</p>` +
        `<p><strong>Como interpretar:</strong> ${esc(ap.como_interpretar)}</p></div>`
      );
    }
    if (item.functions && item.functions.length) {
      blocks.push(...item.functions.map(fn =>
        `<div class="catalog-fn-item"><code>${esc(fn.signature)}</code>${fn.doc ? `<p>${esc(fn.doc)}</p>` : ''}</div>`
      ));
    }
    if (blocks.length) {
      fnEl.innerHTML = blocks.join('');
      fnEl.classList.remove('hidden');
    } else {
      fnEl.innerHTML = '';
      fnEl.classList.add('hidden');
    }
  } else {
    fnEl.innerHTML = '';
    fnEl.classList.add('hidden');
  }

  const toggleBtn = $('#toggleCatalogRaw');
  if (kind === 'skill') {
    toggleBtn.classList.remove('hidden');
    toggleBtn.textContent = 'Ver Markdown bruto';
  } else {
    toggleBtn.classList.add('hidden');
  }

  renderCatalogModalBody();
  if (!modal.open) modal.showModal();
}

function renderCatalogModalBody() {
  if (!activeCatalogItem) return;
  const { kind, item } = activeCatalogItem;
  const body = $('#catalogModalBody');
  const content = item.content || item.description || '';
  if (kind === 'skill' && !showCatalogRaw) {
    body.innerHTML = `<div class="bubble-body">${renderMarkdown(content)}</div>`;
  } else {
    body.innerHTML = `<pre class="raw-code">${esc(content)}</pre>`;
  }
}

function renderCatalogs() {
  const skills = state.catalog?.skills || [];
  const apis = state.catalog?.apis || [];
  const apiByName = new Map(apis.map(a => [a.name, a]));

  $('#skillsList').innerHTML = skills.length
    ? skills.map(x => {
        const apiChips = (x.linked_apis || []).length
          ? `<div class="catalog-chip-list">${x.linked_apis.map(a => {
              const exists = apiByName.has(a);
              return `<button type="button" class="api-ref-chip${exists ? '' : ' missing'}" data-open-kind="api" data-open-name="${esc(a)}">@api:${esc(a)}</button>`;
            }).join('')}</div>`
          : '';
        return `
          <div class="catalog-item catalog-clickable" role="button" tabindex="0" data-open-kind="skill" data-open-name="${esc(x.name)}">
            <div class="catalog-item-head"><b>${esc(x.title || x.name)}</b><span class="catalog-badge">Skill</span></div>
            <span>${esc(x.description || 'Skill local')}</span>
            <div class="catalog-item-foot">
              ${apiChips}
              <span class="catalog-open-hint">Ver tudo →</span>
            </div>
          </div>`;
      }).join('')
    : '<div class="empty-state">Nenhuma skill instalada ainda.</div>';

  $('#apisList').innerHTML = apis.length
    ? apis.map(x => {
        const fnCount = (x.functions || []).length;
        const skillChips = (x.used_by || []).length
          ? `<div class="catalog-chip-list">${x.used_by.map(s => `<button type="button" class="api-ref-chip" data-open-kind="skill" data-open-name="${esc(s)}">Skill: ${esc(s)}</button>`).join('')}</div>`
          : (fnCount ? `<small>${fnCount} ${fnCount === 1 ? 'função' : 'funções'}</small>` : '');
        return `
          <div class="catalog-item catalog-clickable" role="button" tabindex="0" data-open-kind="api" data-open-name="${esc(x.name)}">
            <div class="catalog-item-head"><b>${esc(x.name)}</b><span class="catalog-badge">${x.native ? 'Nativa' : 'Local'}</span></div>
            <span>${esc(x.description || 'Módulo Python')}</span>
            <div class="catalog-item-foot">
              ${skillChips}
              <span class="catalog-open-hint">Ver código →</span>
            </div>
          </div>`;
      }).join('')
    : '<div class="empty-state">Nenhuma API disponível.</div>';

  const messages = state.messages || [];
  const assistants = messages.filter(m => m.role === 'assistant');
  $('#thoughtsList').innerHTML = assistants.length
    ? assistants.slice().reverse().map(m => {
      const idx = messages.indexOf(m);
      const user = idx > 0 ? messages[idx - 1] : null;
      const when = new Date((m.created || 0) * 1000).toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
      const summary = m.meta?.summary ? ` · ${m.meta.summary}` : '';
      const t = m.meta?.thinking || null;
      const badges = [];
      if (t?.nivel) badges.push(thinkBadge(`esforço ${t.nivel}/5`));
      if (t?.ciclos) badges.push(thinkBadge(t.ciclos === '2' ? 'pensou e repensou' : '1 ciclo'));
      const rigor = t?.auditoria_final?.pontuacao_rigor;
      if (typeof rigor === 'number') badges.push(thinkBadge(`rigor ${rigor}/100`, rigorTone(rigor)));
      const draft = t?.rascunho
        ? `<details class="think-draft"><summary>Ver rascunho interno real</summary><pre class="think-draft-text">${esc(t.rascunho)}</pre></details>`
        : '';
      const perguntas = [...new Set([...(t?.auditoria_rascunho?.perguntas || []), ...(t?.auditoria_final?.perguntas || [])])].slice(0, 4);
      const perguntasHtml = perguntas.length
        ? `<div class="think-questions"><b>Repensamento</b><ol>${perguntas.map(p => `<li>${esc(p)}</li>`).join('')}</ol></div>`
        : '';
      return `<div class="catalog-item thought-item">
        <small>${esc(when)}${esc(summary)}</small>
        <b>${esc((user?.content || 'Conversa').slice(0, 100))}</b>
        ${badges.length ? `<div class="think-badges">${badges.join('')}</div>` : ''}
        <span>${esc(m.content.slice(0, 240))}${m.content.length > 240 ? '…' : ''}</span>
        ${draft}${perguntasHtml}
      </div>`;
    }).join('')
    : '<div class="empty-state">As respostas registradas aparecerão aqui.</div>';
}

function getActiveTrackedJobs() {
  const atual = conversaAtualId();
  return [...trackedJobs.values()].filter(j => {
    if (j.status !== 'searching' && j.status !== 'thinking') return false;
    if (j.conversation_id == null || atual == null) return true;
    return Number(j.conversation_id) === Number(atual);
  });
}

function updateStatusIndicators() {
  const cfg = state.config || {};
  const remoto = Boolean(cfg.api_key_oculta);
  const hasKey = Boolean((cfg.api_key || '').trim()) || remoto;
  const provider = cfg.provider || 'OpenAI';
  const model = cfg.model || 'gpt-4o-mini';

  const dot = $('#statusDot');
  const statusTitle = $('#statusTitle');
  const statusModel = $('#statusModel');
  const pill = $('#activeModelPill');
  const pillText = $('#activeModelText');
  const profileLine = $('#profileProviderLine');
  const busyDot = $('#chatBusyDot');

  const activeJobs = getActiveTrackedJobs();
  if (busyDot) busyDot.classList.toggle('hidden', activeJobs.length === 0);
  const notaRemota = $('#remoteKeyNote');
  if (notaRemota) notaRemota.classList.toggle('hidden', !remoto);
  if (statusTitle) {
    statusTitle.textContent = activeJobs.length
      ? (activeJobs[0].step || 'Gerando resposta...')
      : 'Assistente pessoal';
  }

  if (hasKey) {
    dot?.classList.remove('warn');
    if (statusModel) {
      statusModel.textContent = remoto
        ? `${provider} · ${model} (pela rede)`
        : `${provider} · ${model}`;
    }
    pill?.classList.remove('unconfigured');
    if (pillText) pillText.textContent = model;
    if (profileLine) profileLine.textContent = remoto
      ? `${provider} · ${model} · acesso pela rede`
      : `${provider} · ${model}`;
  } else {
    dot?.classList.add('warn');
    if (statusModel) statusModel.textContent = 'Configurar chave da IA';
    pill?.classList.add('unconfigured');
    if (pillText) pillText.textContent = 'Configurar IA';
    if (profileLine) profileLine.textContent = 'Chave não configurada';
  }
}

/* ---------------- Chromium dentro do chat ---------------- */
function capturaUrl(quadro) {
  if (!quadro || !quadro.id) return '';
  const sufixo = codigoAcesso ? `?codigo=${encodeURIComponent(codigoAcesso)}` : '';
  return `${API_BASE}/api/navegador/captura/${encodeURIComponent(quadro.id)}${sufixo}`;
}

function hostDe(url) {
  try {
    return new URL(url).host || url;
  } catch {
    return url || '';
  }
}

/* Mini tela do Chromium: mostra o último quadro real capturado em headless.
   Clicar abre o visualizador grande. */
function renderMiniNavegador(nav, opcoes = {}) {
  const quadros = Array.isArray(nav?.quadros) ? nav.quadros.filter(q => q && q.id) : [];
  if (!quadros.length) return '';
  const ativo = Boolean(opcoes.ativo ?? nav?.ativo);
  const ultimo = quadros[quadros.length - 1];
  const endereco = ultimo.url || nav?.url || '';
  const host = hostDe(endereco) || 'Chromium do Art';
  const legenda = ultimo.rotulo || (ativo ? 'carregando…' : 'última tela aberta');
  const total = quadros.length;

  const resumo = quadros.map(q => ({ id: q.id, url: q.url || '', rotulo: q.rotulo || '' }));
  return `
    <div class="mini-nav${ativo ? ' ativo' : ''}">
      <button type="button" class="mini-nav-frame" data-abrir-quadro="${esc(ultimo.id)}"
        data-quadros="${esc(JSON.stringify(resumo))}"
        title="Clique para ampliar">
        <img src="${esc(capturaUrl(ultimo))}" alt="Tela do Chromium em ${esc(host)}"
          loading="lazy" referrerpolicy="no-referrer">
        <span class="mini-nav-scan" aria-hidden="true"></span>
        ${ativo ? '<span class="mini-nav-live">ao vivo</span>' : ''}
        <span class="mini-nav-zoom" aria-hidden="true">⤢</span>
      </button>
      <div class="mini-nav-bar">
        <span class="mini-nav-dot${ativo ? ' on' : ''}" aria-hidden="true"></span>
        <span class="mini-nav-host" title="${esc(endereco)}">${esc(host)}</span>
        <span class="mini-nav-tag">${total} quadro${total === 1 ? '' : 's'}</span>
      </div>
      <div class="mini-nav-caption">${esc(legenda)}${ativo ? '' : ' · clique para ampliar'}</div>
    </div>`;
}

function renderJobBubble(job) {
  if (job.status === 'error') {
    return `<div class="bubble assistant error-bubble" data-job-id="${esc(job.id)}">${esc(job.error || 'Falha ao gerar resposta.')}</div>`;
  }
  const passos = Array.isArray(job.passos) ? job.passos : [];
  const nav = job.navegador || {};
  const temNav = Array.isArray(nav.quadros) && nav.quadros.length > 0;
  const listaPassos = passos.length
    ? `<ul class="meta-actions think-steps">${passos.map(p => `<li><strong>•</strong><span>${esc(p.texto)}</span></li>`).join('')}</ul>`
    : '';
  const pesq = job.pesquisa && typeof job.pesquisa === 'object' ? job.pesquisa : null;
  const pesqResumo = pesq ? renderPesquisaResumo({
    rodadas: pesq.rodadas,
    paginas: pesq.paginas,
    total_fontes: Array.isArray(pesq.fontes) ? pesq.fontes.length : pesq.fontes,
    confianca: pesq.confianca
  }) : '';
  return `
    <div class="bubble assistant pending-bubble" data-job-id="${esc(job.id)}">
      <div class="pending-head">
        <div class="typing-dots" aria-label="${esc(job.step || 'Pensando')}">
          <i></i><i></i><i></i>
        </div>
        <span class="pending-step">${esc(job.step || 'Pensando na resposta...')}</span>
      </div>
      ${pesqResumo}
      ${passos.length ? `
        <details class="bubble-meta think-block pending-think" open>
          <summary><span class="meta-arrow">›</span> Pensamentos
            <span class="think-badge">${passos.length}</span></summary>
          <div class="meta-body">${listaPassos}</div>
        </details>` : ''}
      ${temNav ? renderMiniNavegador(nav, { ativo: true }) : ''}
    </div>`;
}

function applyAiConfigToForm(cfg, force = false) {
  if (!cfg) return;
  const iaPanel = $('#ia');
  if (!force && (configFormDirty || (iaPanel && iaPanel.contains(document.activeElement)))) {
    return;
  }
  const providerSel = $('#provider');
  const rawProvider = (cfg.provider || 'OpenAI').trim();
  const matchedOption = [...providerSel.options].find(
    o => o.value.toLowerCase() === rawProvider.toLowerCase() || o.text.toLowerCase() === rawProvider.toLowerCase()
  );
  const provider = matchedOption ? matchedOption.value : rawProvider;
  const savedBase = (cfg.base_url || '').trim().replace(/\/+$/, '');
  const belongsToOther = Object.entries(defaults).some(([name, url]) => name !== provider && url === savedBase);

  providerSel.value = provider;
  $('#baseUrl').value = (!savedBase || belongsToOther) ? (defaults[provider] || savedBase) : savedBase;
  $('#apiKey').value = cfg.api_key || '';
  if (cfg.model) {
    const sel = $('#model');
    const existing = [...sel.options].some(o => o.value === cfg.model || o.text === cfg.model);
    if (!existing) {
      sel.innerHTML = `<option value="${esc(cfg.model)}">${esc(cfg.model)}</option>` + sel.innerHTML;
    }
    sel.value = cfg.model;
  }
}

/* ---------------- Conversas e esforço ---------------- */
function conversaAtualId() {
  const id = state.conversation_id ?? state.conversa?.id ?? null;
  return id == null || id === '' ? null : Number(id);
}

function renderConversas() {
  const sel = $('#conversaSelect');
  if (!sel) return;
  const lista = [...(state.conversations || [])]
    .filter(c => c && c.id != null)
    .sort((a, b) => (Number(b.updated) || 0) - (Number(a.updated) || 0));
  const atual = conversaAtualId();
  const assinatura = JSON.stringify([atual, lista.map(c => [c.id, c.title || '', c.updated || 0])]);
  if (assinatura !== conversasAssinatura) {
    conversasAssinatura = assinatura;
    if (!lista.length) {
      sel.innerHTML = '<option value="">Nenhuma conversa ainda</option>';
      sel.disabled = true;
    } else {
      sel.disabled = false;
      sel.innerHTML = lista.map(c => {
        const titulo = c.title || `Conversa ${c.id}`;
        return `<option value="${esc(String(c.id))}">${esc(titulo)}</option>`;
      }).join('');
      if (atual != null && lista.some(c => Number(c.id) === atual)) sel.value = String(atual);
    }
  }
  sel.title = lista.length
    ? `${lista.length} conversa${lista.length === 1 ? '' : 's'} · mais recentes primeiro`
    : 'Nenhuma conversa ainda';
}

function renderEsforco() {
  const seg = $('#esforcoSeg');
  const estado = $('#esforcoEstado');
  if (!seg) return;
  const conv = state.conversa || {};
  const modo = String(conv.effort_mode || 'auto').toLowerCase();
  const nivel = Number.isFinite(Number(conv.effort_level)) ? Number(conv.effort_level) : null;
  const opcoes = [['auto', 'Automático'], ['1', '1'], ['2', '2'], ['3', '3'], ['4', '4'], ['5', '5']];
  const html = opcoes.map(([valor, rotulo]) => {
    const ativo = modo === valor;
    const titulo = valor === 'auto'
      ? `Automático${nivel ? ` · último nível usado: ${nivel}` : ''}`
      : `Fixar esforço no nível ${valor}`;
    return `<button type="button" class="esforco-btn${ativo ? ' active' : ''}" data-esforco="${valor}"
      aria-pressed="${ativo}" title="${esc(titulo)}">${rotulo}</button>`;
  }).join('');
  if (seg.dataset.assinatura !== html) {
    seg.dataset.assinatura = html;
    seg.innerHTML = html;
  }
  if (estado) {
    estado.textContent = modo === 'auto'
      ? `Automático${nivel ? ` · nível ${nivel}` : ''}`
      : `Nível ${modo}`;
    estado.title = modo === 'auto'
      ? 'O Art escolhe o esforço a cada pedido; o número mostra o último nível usado.'
      : 'Esforço fixo nesta conversa.';
  }
}

async function salvarEsforco(modo) {
  const valor = String(modo || '').toLowerCase();
  if (!['auto', '1', '2', '3', '4', '5'].includes(valor)) return;
  let id = conversaAtualId();
  if (id == null) id = await garantirConversa();
  if (id == null) {
    showToast('Envie uma mensagem para começar a conversa.', 'error');
    return;
  }
  try {
    const d = await api(`/api/conversations/${encodeURIComponent(id)}`, {
      method: 'POST',
      body: JSON.stringify({ effort_mode: valor })
    });
    state.conversa = { ...(state.conversa || {}), ...(d.conversation || {}), effort_mode: valor };
    state.conversation_id = state.conversa.id ?? id;
    const item = (state.conversations || []).find(c => Number(c.id) === Number(state.conversation_id));
    if (item) {
      item.effort_mode = valor;
      if (state.conversa.effort_level != null) item.effort_level = state.conversa.effort_level;
    }
    renderEsforco();
  } catch (e) {
    showToast(`Não foi possível salvar o esforço: ${e.message}`, 'error');
    renderEsforco();
  }
}

async function garantirConversa() {
  const atual = conversaAtualId();
  if (atual != null) return atual;
  try {
    const d = await api('/api/conversations', { method: 'POST', body: '{}' });
    if (d.conversation && d.conversation.id != null) {
      state.conversa = d.conversation;
      state.conversation_id = d.conversation.id;
      if (Array.isArray(d.conversations)) state.conversations = d.conversations;
      render();
      return state.conversation_id;
    }
  } catch { }
  return null;
}

function limparJobsAcompanhados() {
  trackedJobs.clear();
  if (jobPollTimer !== null) {
    clearTimeout(jobPollTimer);
    jobPollTimer = null;
  }
}

async function trocarConversa(id) {
  limparJobsAcompanhados();
  pendingAttachments = [];
  renderAnexoChips();
  try {
    await load(id);
    const input = $('#messageInput');
    if (input && currentPage !== 'chat') switchPage('chat');
  } catch (e) {
    showToast(`Não foi possível abrir a conversa: ${e.message}`, 'error');
    renderConversas();
  }
}

async function criarConversa() {
  const btn = $('#novaConversa');
  if (btn) btn.disabled = true;
  pendingAttachments = [];
  renderAnexoChips();
  try {
    const d = await api('/api/conversations', { method: 'POST', body: '{}' });
    if (Array.isArray(d.conversations)) state.conversations = d.conversations;
    const novoId = d.conversation?.id ?? null;
    limparJobsAcompanhados();
    if (novoId != null) await load(novoId);
    else await load();
    $('#messageInput')?.focus();
    showToast('Nova conversa criada.', 'success');
  } catch (e) {
    showToast(`Não foi possível criar a conversa: ${e.message}`, 'error');
    renderConversas();
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* Apaga a conversa atual. Se for a última, o backend cria uma "Conversa
   inicial" vazia automaticamente. */
async function apagarConversaAtual() {
  const btn = $('#apagarConversa');
  const id = conversaAtualId();
  if (id == null) {
    showToast('Não há conversa para apagar.', 'info');
    return;
  }
  const lista = state.conversations || [];
  const alvo = lista.find(c => Number(c.id) === Number(id));
  const titulo = alvo?.title || state.conversa?.title || `Conversa ${id}`;
  const ultima = lista.length <= 1;
  const confirmado = await askConfirm(
    'Apagar conversa',
    ultima
      ? `"${titulo}" será apagada. Como é a última conversa, o Art vai criar automaticamente uma "Conversa inicial" vazia. Continuar?`
      : `Tem certeza de que deseja apagar "${titulo}"? As mensagens dessa conversa não podem ser recuperadas.`,
    'Apagar conversa'
  );
  if (!confirmado) return;
  if (btn) btn.disabled = true;
  try {
    limparJobsAcompanhados();
    const d = await api(`/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' });
    if (Array.isArray(d.conversations)) state.conversations = d.conversations;
    const destino = d.conversation_id ?? d.conversations?.[0]?.id ?? null;
    if (destino != null) await load(destino);
    else await load();
    showToast(
      d.recriada
        ? 'Conversa apagada. Criei uma "Conversa inicial".'
        : 'Conversa apagada.',
      'success'
    );
    $('#messageInput')?.focus();
  } catch (e) {
    showToast(`Não foi possível apagar a conversa: ${e.message}`, 'error');
    renderConversas();
  } finally {
    if (btn) btn.disabled = false;
  }
}

$('#novaConversa').onclick = () => criarConversa();
$('#apagarConversa').onclick = () => apagarConversaAtual();

/* ---------------- Anexos de documentos ---------------- */
const ANEXO_MAX_MB = 40;

function formatarBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

function renderAnexoChips() {
  const box = $('#anexoChips');
  if (!box) return;
  if (!pendingAttachments.length) {
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  box.classList.remove('hidden');
  box.innerHTML = pendingAttachments.map(a => `
    <span class="anexo-chip${a.extraido === false ? ' falhou' : ''}"
      title="${esc(a.erro || (a.extraido === false ? 'Sem texto extraível' : formatarCharsAnexo(a)))}">
      <span class="anexo-chip-icone">${a.extraido === false ? '⚠️' : '📄'}</span>
      <span class="anexo-chip-nome">${esc(a.nome || 'arquivo')}</span>
      <small>${esc(a.chars ? `${a.chars} caracteres` : (a.extraido === false ? 'sem texto' : formatarBytes(a.tamanho)))}</small>
      <button type="button" class="anexo-chip-remover" data-remover-anexo="${esc(a.id)}"
        title="Remover anexo" aria-label="Remover ${esc(a.nome || 'anexo')}">×</button>
    </span>`).join('');
}

function formatarCharsAnexo(a) {
  return a.extraido === false ? 'Não foi possível extrair texto' : `${a.chars || 0} caracteres extraídos`;
}

function removerAnexoPendente(id) {
  pendingAttachments = pendingAttachments.filter(a => String(a.id) !== String(id));
  renderAnexoChips();
}

$('#anexoChips')?.addEventListener('click', e => {
  const botao = e.target.closest('[data-remover-anexo]');
  if (botao) removerAnexoPendente(botao.dataset.removerAnexo);
});

function lerArquivoBase64(arquivo) {
  return new Promise((resolve, reject) => {
    const leitor = new FileReader();
    leitor.onload = () => {
      const resultado = String(leitor.result || '');
      const virgula = resultado.indexOf(',');
      resolve(virgula >= 0 ? resultado.slice(virgula + 1) : resultado);
    };
    leitor.onerror = () => reject(new Error('não foi possível ler o arquivo'));
    leitor.readAsDataURL(arquivo);
  });
}

async function enviarAnexoArquivo(arquivo) {
  const nome = arquivo?.name || 'arquivo';
  if (!arquivo || !arquivo.size) {
    showToast(`"${nome}" está vazio.`, 'warn');
    return;
  }
  if (arquivo.size > ANEXO_MAX_MB * 1024 * 1024) {
    showToast(`"${nome}" é maior que ${ANEXO_MAX_MB} MB.`, 'error');
    return;
  }
  anexoUploadando += 1;
  renderAnexoChips();
  showToast(`Processando "${nome}"…`, 'info');
  try {
    const base64 = await lerArquivoBase64(arquivo);
    const d = await api('/api/anexos', {
      method: 'POST',
      body: JSON.stringify({
        nome: arquivo.name,
        tipo: arquivo.type || '',
        dados_base64: base64
      })
    });
    if (!d.ok || !d.anexo) {
      showToast(d.erro || `Não foi possível anexar "${nome}".`, 'error');
      return;
    }
    pendingAttachments.push(d.anexo);
    renderAnexoChips();
    if (d.aviso) showToast(`${nome}: ${d.aviso}`, 'warn');
    else showToast(`"${nome}" anexado (${d.anexo.chars} caracteres).`, 'success');
  } catch (e) {
    showToast(`Falha ao anexar "${nome}": ${e.message}`, 'error');
  } finally {
    anexoUploadando = Math.max(0, anexoUploadando - 1);
    renderAnexoChips();
  }
}

async function anexarArquivos(lista) {
  const arquivos = [...(lista || [])].slice(0, 12);
  for (const arquivo of arquivos) await enviarAnexoArquivo(arquivo);
}

$('#anexar').onclick = () => $('#anexoInput').click();
$('#anexoInput').onchange = async e => {
  const arquivos = [...(e.target.files || [])];
  e.target.value = '';
  await anexarArquivos(arquivos);
};

/* Arrastar e soltar arquivos no compositor/na conversa. */
(function initAnexoDropZone() {
  const area = $('.composer-wrap');
  if (!area) return;
  let profundidade = 0;
  area.addEventListener('dragenter', e => {
    if (!e.dataTransfer || ![...(e.dataTransfer.types || [])].includes('Files')) return;
    e.preventDefault();
    profundidade += 1;
    area.classList.add('arrastando');
  });
  area.addEventListener('dragover', e => {
    if (e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files')) e.preventDefault();
  });
  area.addEventListener('dragleave', () => {
    profundidade = Math.max(0, profundidade - 1);
    if (!profundidade) area.classList.remove('arrastando');
  });
  area.addEventListener('drop', async e => {
    if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
    e.preventDefault();
    profundidade = 0;
    area.classList.remove('arrastando');
    await anexarArquivos(e.dataTransfer.files);
  });
  document.addEventListener('paste', async e => {
    const arquivos = [...(e.clipboardData?.files || [])];
    if (!arquivos.length) return;
    if (document.activeElement && document.activeElement.id !== 'messageInput') return;
    e.preventDefault();
    await anexarArquivos(arquivos);
  });
})();

/* ---------------- Workspace da conversa ---------------- */
function workspaceAtivo() {
  const w = state.workspace || workspaceData;
  return w && w.ativo && w.caminho ? w : null;
}

function renderWorkspacePill() {
  const pill = $('#workspacePill');
  if (!pill) return;
  const w = workspaceAtivo();
  if (!w) {
    pill.classList.add('hidden');
    return;
  }
  pill.classList.remove('hidden');
  $('#workspacePillNome').textContent = w.nome || 'Workspace';
  pill.title = `Workspace: ${w.caminho} — clique para gerenciar`;
}

function renderWorkspaceModal() {
  const w = workspaceData || state.workspace || {};
  const atual = $('#workspaceAtual');
  if (atual) {
    atual.innerHTML = w.ativo && w.caminho
      ? `<b>${esc(w.nome || 'Workspace')}</b><code>${esc(w.caminho)}</code>
         <span class="workspace-count">${esc(String((w.itens || []).length))} item(ns) na prévia</span>`
      : 'Nenhum Workspace ativo nesta conversa.';
  }
  const campo = $('#workspaceCaminho');
  if (campo && w.caminho && document.activeElement !== campo) campo.value = w.caminho;
  const remover = $('#workspaceRemover');
  if (remover) remover.disabled = !(w.ativo && w.caminho);
  const arvore = $('#workspaceArvore');
  if (!arvore) return;
  const itens = Array.isArray(w.itens) ? w.itens : [];
  if (!w.ativo) {
    arvore.innerHTML = '<p class="workspace-vazio">Escolha uma pasta para o Art trabalhar dentro dela nesta conversa.</p>';
    return;
  }
  if (!itens.length) {
    arvore.innerHTML = '<p class="workspace-vazio">Pasta vazia (ou sem itens na prévia).</p>';
    return;
  }
  arvore.innerHTML = itens.map(item => {
    const nivel = String(item.caminho || '').split('/').length - 1;
    const pasta = item.tipo === 'pasta';
    const tamanho = pasta ? '' : formatarBytes(item.tamanho);
    return `<div class="workspace-item" style="padding-left:${8 + nivel * 16}px" title="${esc(item.caminho)}">
        <span class="workspace-item-icone">${pasta ? '📁' : '📄'}</span>
        <span class="workspace-item-nome">${esc(item.nome)}</span>
        <small>${esc(tamanho)}</small>
      </div>`;
  }).join('');
}

async function carregarWorkspace(silencioso = true) {
  try {
    const id = conversaAtualId();
    const sufixo = id != null ? `?conversation_id=${encodeURIComponent(id)}` : '';
    const d = await api('/api/workspace' + sufixo);
    workspaceData = d.workspace || null;
    if (state) state.workspace = workspaceData;
    renderWorkspacePill();
    renderWorkspaceModal();
    return workspaceData;
  } catch (e) {
    if (!silencioso) showToast(`Não foi possível carregar o Workspace: ${e.message}`, 'error');
    return null;
  }
}

async function abrirWorkspaceModal() {
  const modal = $('#workspaceModal');
  if (!modal) return;
  workspaceData = state.workspace || null;
  renderWorkspaceModal();
  if (typeof modal.showModal === 'function') modal.showModal();
  else modal.setAttribute('open', '');
  await carregarWorkspace();
}

function fecharWorkspaceModal() {
  const modal = $('#workspaceModal');
  if (modal && typeof modal.close === 'function') modal.close();
}

async function aplicarWorkspace(caminho) {
  try {
    const d = await api('/api/workspace', {
      method: 'POST',
      body: JSON.stringify({ conversation_id: conversaAtualId(), caminho: caminho || '' })
    });
    workspaceData = d.workspace || null;
    state.workspace = workspaceData;
    if (d.conversation) state.conversa = { ...(state.conversa || {}), ...d.conversation };
    const item = (state.conversations || []).find(c => Number(c.id) === Number(state.conversation_id));
    if (item && d.conversation) item.workspace = d.conversation.workspace;
    renderWorkspacePill();
    renderWorkspaceModal();
    showToast(caminho ? 'Workspace definido para esta conversa.' : 'Workspace removido desta conversa.',
      'success');
  } catch (e) {
    showToast(`Não foi possível salvar o Workspace: ${e.message}`, 'error');
  }
}

$('#workspaceBtn').onclick = () => abrirWorkspaceModal();
$('#workspacePill').onclick = () => abrirWorkspaceModal();
$('#closeWorkspaceModal').onclick = fecharWorkspaceModal;
$('#workspaceFechar').onclick = fecharWorkspaceModal;
$('#workspaceAtualizar').onclick = () => carregarWorkspace(false);
$('#workspaceEscolher').onclick = async () => {
  const botao = $('#workspaceEscolher');
  botao.disabled = true;
  botao.textContent = 'Escolhendo…';
  try {
    const d = await api('/api/workspace/selecionar', { method: 'POST', body: '{}' });
    if (d.cancelado) return;
    if (d.ok && d.caminho) {
      $('#workspaceCaminho').value = d.caminho;
      await aplicarWorkspace(d.caminho);
    } else {
      showToast(d.erro || 'Não foi possível escolher a pasta.', 'error');
    }
  } catch (e) {
    showToast(e.message, 'error');
  } finally {
    botao.disabled = false;
    botao.textContent = 'Escolher pasta…';
  }
};
$('#workspaceAplicar').onclick = async () => {
  const caminho = ($('#workspaceCaminho').value || '').trim();
  if (!caminho) {
    showToast('Digite o caminho ou clique em "Escolher pasta…".', 'warn');
    return;
  }
  await aplicarWorkspace(caminho);
};
$('#workspaceRemover').onclick = async () => {
  const ok = await askConfirm(
    'Remover Workspace',
    'A pasta deixará de estar ligada a esta conversa. Nada dentro dela será apagado. Continuar?',
    'Remover'
  );
  if (!ok) return;
  $('#workspaceCaminho').value = '';
  await aplicarWorkspace('');
};
$('#workspaceModal').addEventListener('click', e => {
  if (e.target === $('#workspaceModal')) fecharWorkspaceModal();
});

/* ---------------- Painel lateral de recursos ---------------- */
const RECURSOS_ABERTO_CHAVE = 'art-recursos-aberto';

function recursosAbertos() {
  return $('#recursosPanel')?.dataset.aberto === 'true';
}

function setRecursosAberto(aberto, persist = true) {
  const painel = $('#recursosPanel');
  if (!painel) return;
  const ligado = Boolean(aberto);
  painel.dataset.aberto = ligado ? 'true' : 'false';
  painel.classList.toggle('aberto', ligado);
  const body = $('#recursosBody');
  if (body) body.setAttribute('aria-hidden', ligado ? 'false' : 'true');
  const toggle = $('#recursosToggle');
  if (toggle) {
    toggle.setAttribute('aria-expanded', ligado ? 'true' : 'false');
    toggle.setAttribute('aria-label', ligado ? 'Fechar painel de recursos' : 'Abrir painel de recursos');
  }
  if (persist) localStorage.setItem(RECURSOS_ABERTO_CHAVE, ligado ? '1' : '0');
}

function numOuZero(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

/* Junta o que veio do /api/state com o que está acontecendo agora nos jobs. */
function recursosAgregados() {
  const recursos = {
    buscas: numOuZero(state.recursos?.buscas),
    paginas: numOuZero(state.recursos?.paginas),
    rodadas_pesquisa: numOuZero(state.recursos?.rodadas_pesquisa),
    passadas_ia: numOuZero(state.recursos?.passadas_ia),
    interacoes: numOuZero(state.recursos?.interacoes),
    segundos: numOuZero(state.recursos?.segundos),
    capturas: numOuZero(state.recursos?.capturas),
    fontes: Array.isArray(state.recursos?.fontes) ? [...state.recursos.fontes] : [],
    apis: Array.isArray(state.recursos?.apis) ? [...state.recursos.apis] : [],
    tarefas: Array.isArray(state.recursos?.tarefas) ? [...state.recursos.tarefas] : [],
    quadros: Array.isArray(state.recursos?.quadros) ? [...state.recursos.quadros] : []
  };

  const jobs = getActiveTrackedJobs();
  if (jobs.length) {
    recursos.gerando = true;
    for (const job of jobs) {
      const r = job.recursos || {};
      recursos.buscas = Math.max(recursos.buscas, numOuZero(r.buscas));
      recursos.paginas = Math.max(recursos.paginas, numOuZero(r.paginas));
      recursos.rodadas_pesquisa = Math.max(recursos.rodadas_pesquisa,
        numOuZero(r.rodadas_pesquisa ?? r.rodadas));
      recursos.passadas_ia = Math.max(recursos.passadas_ia, numOuZero(r.passadas_ia));
      recursos.interacoes = Math.max(recursos.interacoes, numOuZero(r.interacoes));
      recursos.segundos = Math.max(recursos.segundos, numOuZero(r.segundos));
      recursos.capturas = Math.max(recursos.capturas, numOuZero(r.capturas));
      if (Array.isArray(r.fontes)) {
        for (const fonte of r.fontes) {
          if (fonte && (fonte.url || fonte.title)) {
            const chave = fonte.url || fonte.title;
            if (!recursos.fontes.some(f => (f.url || f.title) === chave)) recursos.fontes.push(fonte);
          }
        }
      }
      if (Array.isArray(r.apis)) {
        for (const apiInfo of r.apis) {
          if (apiInfo && apiInfo.name && !recursos.apis.some(a => a.name === apiInfo.name)) recursos.apis.push(apiInfo);
        }
      }
      if (Array.isArray(r.tarefas)) {
        for (const tarefa of r.tarefas) {
          if (tarefa && !recursos.tarefas.some(t => (t.titulo || t.tipo) === (tarefa.titulo || tarefa.tipo))) {
            recursos.tarefas.push(tarefa);
          }
        }
      }
      const pesq = job.pesquisa || null;
      if (pesq && typeof pesq === 'object') {
        recursos.rodadas_pesquisa = Math.max(recursos.rodadas_pesquisa, numOuZero(pesq.rodadas));
        recursos.paginas = Math.max(recursos.paginas, numOuZero(pesq.paginas));
        recursos.consulta = pesq.consulta || recursos.consulta || '';
        const fontesJob = Array.isArray(pesq.fontes) ? pesq.fontes : null;
        if (fontesJob) {
          for (const fonte of fontesJob) {
            if (!fonte) continue;
            const chave = fonte.url || fonte.title;
            if (chave && !recursos.fontes.some(f => (f.url || f.title) === chave)) recursos.fontes.push(fonte);
          }
        }
      }
      const quadros = Array.isArray(job.navegador?.quadros) ? job.navegador.quadros : [];
      for (const quadro of quadros) {
        if (quadro && quadro.id && !recursos.quadros.some(q => q.id === quadro.id)) recursos.quadros.push(quadro);
      }
      if (Array.isArray(job.capturas)) {
        for (const quadro of job.capturas) {
          if (quadro && quadro.id && !recursos.quadros.some(q => q.id === quadro.id)) recursos.quadros.push(quadro);
        }
      }
    }
  }

  // Fora da geração, usa as capturas da última resposta do navegador.
  if (!recursos.quadros.length) {
    const mensagens = state.messages || [];
    for (let i = mensagens.length - 1; i >= 0; i--) {
      const quadros = mensagens[i]?.meta?.thinking?.navegador?.quadros;
      if (Array.isArray(quadros) && quadros.length) {
        recursos.quadros = quadros.filter(q => q && q.id);
        break;
      }
    }
  }
  const ultimo = (state.messages || []).filter(m => m.role === 'assistant' && m.meta?.recursos).pop();
  if (ultimo && !jobs.length && !state.recursos) {
    const r = ultimo.meta.recursos;
    for (const chave of ['buscas', 'paginas', 'rodadas_pesquisa', 'passadas_ia', 'interacoes', 'segundos', 'capturas']) {
      recursos[chave] = Math.max(recursos[chave], numOuZero(r[chave]));
    }
    if (Array.isArray(r.fontes)) {
      for (const fonte of r.fontes) {
        const chave = fonte.url || fonte.title;
        if (chave && !recursos.fontes.some(f => (f.url || f.title) === chave)) recursos.fontes.push(fonte);
      }
    }
  }
  return recursos;
}

function metricaRecurso(rotulo, valor) {
  return `<div class="recurso-metrica"><b>${esc(String(valor))}</b><span>${esc(rotulo)}</span></div>`;
}

function renderRecursos() {
  const box = $('#recursosContent');
  if (!box) return;
  const r = recursosAgregados();
  const blocos = [];

  const metricas = [];
  if (r.buscas) metricas.push(metricaRecurso('buscas', r.buscas));
  if (r.paginas) metricas.push(metricaRecurso('páginas', r.paginas));
  if (r.rodadas_pesquisa) metricas.push(metricaRecurso('rodadas', r.rodadas_pesquisa));
  if (r.passadas_ia) metricas.push(metricaRecurso('passadas de IA', r.passadas_ia));
  if (r.interacoes) metricas.push(metricaRecurso('interações', r.interacoes));
  if (r.capturas) metricas.push(metricaRecurso('capturas', r.capturas));
  if (r.segundos) metricas.push(metricaRecurso('segundos', Math.round(r.segundos)));

  const fontesHtml = r.fontes.length
    ? `<ul class="recursos-fontes">${r.fontes.slice(0, 40).map(f => `
        <li><a href="${esc(f.url || '#')}" target="_blank" rel="noopener noreferrer"
          title="${esc(f.url || '')}">${esc(f.title || hostDe(f.url) || f.url || 'Fonte')}</a></li>`).join('')}</ul>`
    : '<p class="recurso-vazio">Nenhuma fonte consultada.</p>';

  const apisHtml = r.apis.length
    ? `<ul class="recursos-apis">${r.apis.map(a => `
        <li><span class="think-badge ${a.ok === false ? 'bad' : 'ok'}">${a.ok === false ? '✕' : '✓'}</span>
          <code>${esc(a.name || '')}${a.function ? `.${esc(a.function)}` : ''}</code></li>`).join('')}</ul>`
    : '';

  blocos.push(`
    <section class="recurso-secao">
      <h3>Recursos utilizados</h3>
      ${r.gerando ? '<span class="recurso-ao-vivo"><i></i> em andamento</span>' : ''}
      ${r.consulta ? `<p class="recurso-consulta" title="${esc(r.consulta)}">“${esc(r.consulta)}”</p>` : ''}
      ${metricas.length
        ? `<div class="recursos-metricas">${metricas.join('')}</div>`
        : '<p class="recurso-vazio">Nada usado ainda nesta conversa.</p>'}
      <h4>Fontes (${r.fontes.length})</h4>
      ${fontesHtml}
      ${apisHtml ? `<h4>APIs chamadas (${r.apis.length})</h4>${apisHtml}` : ''}
    </section>`);

  const tarefasHtml = r.tarefas.length
    ? `<ul class="recursos-tarefas">${r.tarefas.slice(0, 30).map(t => `
        <li>
          <span class="recurso-ok ${t.ok === false ? 'falhou' : ''}">${t.ok === false ? '✕' : '✓'}</span>
          <span>${esc(t.titulo || t.tipo || 'tarefa')}</span>
          ${t.tipo && t.titulo ? `<small>${esc(t.tipo)}</small>` : ''}
        </li>`).join('')}</ul>`
    : '<p class="recurso-vazio">Nenhuma tarefa criada.</p>';
  blocos.push(`
    <section class="recurso-secao">
      <h3>Tarefas criadas</h3>
      ${tarefasHtml}
    </section>`);

  const quadros = r.quadros.slice(-8);
  const quadrosHtml = quadros.length
    ? (() => {
      const resumo = quadros.map(q => ({ id: q.id, url: q.url || '', rotulo: q.rotulo || '' }));
      return `<div class="recursos-capturas">${quadros.map(q => `
        <button type="button" class="recurso-shot" data-abrir-quadro="${esc(q.id)}"
          data-quadros="${esc(JSON.stringify(resumo))}" title="Ampliar captura do Chromium">
          <img src="${esc(capturaUrl(q))}" alt="Captura de ${esc(hostDe(q.url) || 'página')}" loading="lazy"
            referrerpolicy="no-referrer">
        </button>`).join('')}</div>`;
    })()
    : '<p class="recurso-vazio">Nenhuma captura do Chromium.</p>';
  blocos.push(`
    <section class="recurso-secao">
      <h3>Navegador / OCR</h3>
      <p class="recurso-dica">Clique numa miniatura para abrir o visualizador.</p>
      ${quadrosHtml}
    </section>`);

  const html = blocos.join('');
  if (box.dataset.assinatura !== html) {
    box.dataset.assinatura = html;
    box.innerHTML = html;
    box.querySelectorAll('.recurso-shot img').forEach(img => {
      img.addEventListener('error', () => img.closest('.recurso-shot')?.classList.add('expirado'), { once: true });
    });
  }

  const badge = $('#recursosBadge');
  if (badge) {
    const total = r.quadros.length;
    badge.textContent = String(total);
    badge.classList.toggle('hidden', total === 0);
  }
  $('#recursosToggle')?.classList.toggle('ativo', Boolean(r.gerando));
}

function syncRecursos() {
  renderRecursos();
}

function render() {
  const box = $('#messages');
  const messages = state.messages || [];
  artUiModals.clear();
  const jobsHtml = [...trackedJobs.values()].map(renderJobBubble).join('');
  box.innerHTML = messages.map(renderMessageBubble).join('') + jobsHtml;
  box.scrollTop = box.scrollHeight;
  // As capturas do navegador chegam depois: se o usuário está no fim da
  // conversa, mantém a vista colada no fim em vez de deixar o quadro pular.
  box.querySelectorAll('.mini-nav img').forEach(img => {
    if (img.complete) return;
    img.addEventListener('load', () => {
      const distancia = box.scrollHeight - box.scrollTop - box.clientHeight;
      if (distancia < 220) box.scrollTop = box.scrollHeight;
    }, { once: true });
    // Capturas ficam só em memória: depois de um tempo o quadro expira.
    img.addEventListener('error', () => {
      img.closest('.mini-nav')?.classList.add('expirado');
    }, { once: true });
  });
  document.body.classList.toggle('tem-conversa', messages.length > 0);

  $('#welcomeState').classList.toggle('hidden', messages.length > 0 || trackedJobs.size > 0);
  renderMemories();

  const assistantCount = messages.filter(m => m.role === 'assistant').length;
  const memoryCount = (state.memories || []).length;
  $('#profileStats').textContent = `${assistantCount} ${assistantCount === 1 ? 'resposta' : 'respostas'} · ${memoryCount} ${memoryCount === 1 ? 'memória' : 'memórias'}`;

  renderCatalogs();
  renderConversas();
  renderEsforco();
  syncRecursos();
  syncPermissionFab();
  renderWorkspacePill();
  renderAnexoChips();
  if ($('#workspaceModal')?.open) renderWorkspaceModal();

  if (state.config) {
    applyAiConfigToForm(state.config, false);
  }
  updateStatusIndicators();
}

function renderPrompts() {
  const prompts = state.prompts || {};
  $('#promptEditors').innerHTML = Object.entries(prompts).map(([k, v]) => `
    <div class="prompt-row">
      <input value="${esc(k)}" aria-label="Nome do prompt">
      <textarea aria-label="Conteúdo do prompt">${esc(v)}</textarea>
      <button type="button" class="delete" title="Excluir" aria-label="Excluir prompt">×</button>
    </div>`).join('');
  bindPromptDeletes();
}

function bindPromptDeletes() {
  $$('#promptEditors .delete').forEach(b => {
    b.onclick = () => b.closest('.prompt-row').remove();
  });
}

function setTheme(theme) {
  const dark = theme === 'escuro';
  document.body.classList.toggle('dark', dark);
  $('#theme').value = theme;
  localStorage.setItem('art-theme', theme);
  $$('.theme-card').forEach(card => card.classList.toggle('active', card.dataset.themeChoice === theme));
  const metaTheme = $('meta[name="theme-color"]');
  if (metaTheme) metaTheme.setAttribute('content', dark ? '#1d1e1b' : '#f8f8f6');
}

function switchPage(pageId) {
  currentPage = pageId;
  $$('.nav').forEach(x => x.classList.toggle('active', x.dataset.page === pageId));
  $$('.page').forEach(x => x.classList.toggle('shown', x.id === pageId));
  const activeNav = $(`.nav[data-page="${pageId}"] span:last-child`);
  if (activeNav) $('#currentSection').textContent = activeNav.textContent;
  document.body.classList.toggle('pagina-chat', pageId === 'chat');
  $('#recursosPanel')?.classList.toggle('oculto', pageId !== 'chat');
  if (pageId === 'chat') {
    requestAnimationFrame(() => {
      const box = $('#messages');
      if (box) box.scrollTop = box.scrollHeight;
    });
  }
}

function autoResizeComposer() {
  const input = $('#messageInput');
  if (!input) return;
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 160) + 'px';
}

function syncActiveJobsFromState() {
  const atual = conversaAtualId();
  for (const job of (state.active_jobs || [])) {
    // Só acompanhamos jobs da conversa aberta: tarefas de outras conversas
    // continuam no servidor e reaparecem quando o usuário voltar para elas.
    if (job.conversation_id != null && atual != null && Number(job.conversation_id) !== Number(atual)) continue;
    if (!trackedJobs.has(job.id)) {
      trackedJobs.set(job.id, job);
    }
  }
  if (getActiveTrackedJobs().length > 0) {
    ensureJobPolling();
  }
}

function ensureJobPolling() {
  if (jobPollTimer !== null) return;
  jobPollTimer = setTimeout(pollTrackedJobs, 500);
}

async function pollTrackedJobs() {
  jobPollTimer = null;
  if (semAcesso) return;
  const active = getActiveTrackedJobs().filter(j => !String(j.id).startsWith('local-'));
  if (!active.length) return;

  let needsStateReload = false;
  let stepUpdated = false;
  let hadError = false;
  let precisaRender = false;
  let recursosAtualizados = false;

  await Promise.all(active.map(async job => {
    try {
      const d = await api('/api/jobs/' + encodeURIComponent(job.id));
      const latest = d.job;
      if (!latest) return;

      if (latest.status === 'done') {
        trackedJobs.delete(job.id);
        needsStateReload = true;
        if (currentPage !== 'chat') {
          showToast('Art respondeu na aba Conversar.', 'success');
        }
      } else if (latest.status === 'cancelled') {
        trackedJobs.delete(job.id);
        needsStateReload = true;
      } else if (latest.status === 'error') {
        trackedJobs.set(job.id, latest);
        hadError = true;
        showToast(latest.error || 'Erro ao gerar resposta.', 'error');
      } else {
        const prev = trackedJobs.get(job.id);
        const mudouPasso = !prev || prev.step !== latest.step || prev.status !== latest.status;
        const mudouQuadros = (prev?.navegador?.quadros?.length || 0)
          !== (latest?.navegador?.quadros?.length || 0);
        const mudouPassos = (prev?.passos?.length || 0) !== (latest?.passos?.length || 0);
        const mudouRecursos = JSON.stringify(prev?.recursos || {}) !== JSON.stringify(latest?.recursos || {})
          || JSON.stringify(prev?.pesquisa || {}) !== JSON.stringify(latest?.pesquisa || {});
        if (mudouPasso || mudouQuadros || mudouPassos || mudouRecursos) {
          trackedJobs.set(job.id, latest);
          if (mudouQuadros || mudouPassos) precisaRender = true;
          if (mudouRecursos || mudouQuadros) recursosAtualizados = true;
          stepUpdated = true;
        }
      }
    } catch (err) {
      if (err.message && err.message.includes('não encontrada')) {
        trackedJobs.delete(job.id);
        needsStateReload = true;
      }
    }
  }));

  if (needsStateReload) {
    try {
      await load(conversaAtualId() ?? undefined);
    } catch { }
  } else if (hadError) {
    render();
    await refreshErrorCount();
  } else if (precisaRender) {
    render();
  } else if (stepUpdated) {
    for (const j of getActiveTrackedJobs()) {
      const stepEl = document.querySelector(`.pending-bubble[data-job-id="${CSS.escape(j.id)}"] .pending-step`);
      if (stepEl) stepEl.textContent = j.step || 'Pensando na resposta...';
    }
    if (recursosAtualizados) syncRecursos();
    updateStatusIndicators();
  }

  if (getActiveTrackedJobs().length > 0) {
    ensureJobPolling();
  }
}

/* Carrega o estado. Aceita `load(id)` para abrir uma conversa específica e,
   por compatibilidade, `load(true)` para forçar o formulário de IA. */
async function load(argumento = {}) {
  const conversaId = (typeof argumento === 'number' || typeof argumento === 'string')
    ? argumento
    : (argumento && typeof argumento === 'object' ? argumento.conversationId : null);
  const forceConfigForm = typeof argumento === 'boolean'
    ? argumento
    : Boolean(argumento && typeof argumento === 'object' && argumento.forceConfigForm);
  let caminho = '/api/state';
  if (conversaId != null && conversaId !== '') {
    caminho += `?conversation_id=${encodeURIComponent(conversaId)}`;
  }
  state = await api(caminho);
  state.workspace = state.workspace || (state.conversa && state.conversa.workspace
    ? { ativo: true, caminho: state.conversa.workspace,
        nome: String(state.conversa.workspace).split(/[\\/]/).filter(Boolean).pop() || 'Workspace',
        itens: [] }
    : null);
  workspaceData = state.workspace || null;
  if (state.config) {
    localStorage.setItem('art-ai-config', JSON.stringify(state.config));
  }
  state.conversations = Array.isArray(state.conversations) ? state.conversations : [];
  state.permissoes = Array.isArray(state.permissoes) ? state.permissoes : [];
  state.recursos = state.recursos && typeof state.recursos === 'object' ? state.recursos : {};
  state.conversation_id = state.conversation_id ?? state.conversa?.id ?? null;
  if (state.conversation_id != null) {
    state.conversation_id = Number(state.conversation_id);
    if (!state.conversa || typeof state.conversa !== 'object') {
      const item = state.conversations.find(c => Number(c.id) === state.conversation_id);
      if (item) state.conversa = item;
    }
  }
  syncActiveJobsFromState();
  render();
  if (forceConfigForm && state.config) {
    applyAiConfigToForm(state.config, true);
  }
  renderPrompts();
  syncPermissoes();
  if (toolsData) renderTools();
  await refreshErrorCount();
}

async function refreshErrorCount() {
  if (semAcesso) return;
  try {
    const d = await api('/api/log');
    const n = (d.log.match(/^\[.*?\] ERROR \|/gm) || []).length;
    $('#errorBadge').textContent = n;
    $('#errorBadge').classList.toggle('hidden', n === 0);
  } catch { }
}

async function showErrorLog() {
  try {
    const d = await api('/api/log');
    const errors = (d.log.match(/^\[.*?\] ERROR \|/gm) || []).length;
    $('#errorLog').textContent = d.log || 'Nenhum erro registrado nesta sessão.';
    $('#errorLogCount').textContent = `${errors} ${errors === 1 ? 'erro' : 'erros'}`;
    $('#errorModal').showModal();
  } catch (e) {
    reportClientError(`Não foi possível carregar o log: ${e.message}`, e.stack);
  }
}

/* ---------------- Navigation & Tabs ---------------- */
$('#brandRefresh')?.addEventListener('click', () => window.location.reload());
$('#mobileBrandRefresh')?.addEventListener('click', () => window.location.reload());

$$('.nav').forEach(b => {
  b.onclick = () => switchPage(b.dataset.page);
});

$$('.memory-tab').forEach(b => {
  b.onclick = () => {
    $$('.memory-tab').forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    $$('.memory-pane').forEach(x => x.classList.add('hidden'));
    $('#' + b.dataset.memory + 'Pane').classList.remove('hidden');
  };
});

$$('.tab').forEach(b => {
  b.onclick = () => {
    $$('.tab').forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    $$('.settings-panel').forEach(x => x.classList.add('hidden'));
    $('#' + b.dataset.tab).classList.remove('hidden');
    if (b.dataset.tab === 'ferramentas') loadTools(true);
  };
});

$('#activeModelPill').onclick = () => {
  switchPage('settings');
  $$('.tab').forEach(x => x.classList.toggle('active', x.dataset.tab === 'ia'));
  $$('.settings-panel').forEach(x => x.classList.toggle('hidden', x.id !== 'ia'));
};

$$('.quick-link').forEach(btn => {
  btn.onclick = () => {
    $('#profilePop').classList.remove('open');
    $('#profile').setAttribute('aria-expanded', 'false');
    switchPage(btn.dataset.jump);
  };
});

/* ---------------- Chat ---------------- */
$('#messageInput').addEventListener('input', autoResizeComposer);

/* ---------------- Menções a APIs com "@" ---------------- */
const apiSuggest = { aberto: false, itens: [], indice: 0 };
let apiSuggestTimer = null;

function normalizarBusca(texto) {
  return String(texto || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
}

function tokenMencao() {
  const input = $('#messageInput');
  if (!input) return null;
  const caret = input.selectionStart ?? input.value.length;
  const antes = input.value.slice(0, caret);
  const achado = antes.match(/(?:^|[\s(,;:\[\]])@([a-zA-Z0-9_]*)$/);
  if (!achado) return null;
  return { inicio: caret - achado[1].length - 1, termo: achado[1] };
}

function fecharApiSuggest() {
  apiSuggest.aberto = false;
  apiSuggest.itens = [];
  apiSuggest.indice = 0;
  const box = $('#apiSuggest');
  if (box) {
    box.classList.add('hidden');
    box.innerHTML = '';
  }
}

function destacarApiSugestao(indice) {
  const box = $('#apiSuggest');
  if (!box) return;
  const itens = [...box.querySelectorAll('.api-suggest-item')];
  if (!itens.length) return;
  apiSuggest.indice = (indice + itens.length) % itens.length;
  itens.forEach((item, i) => item.classList.toggle('ativo', i === apiSuggest.indice));
  itens[apiSuggest.indice]?.scrollIntoView({ block: 'nearest' });
}

function renderApiSuggest(termo) {
  const box = $('#apiSuggest');
  if (!box) return;
  const apis = (state.catalog?.apis || []).slice();
  const q = normalizarBusca(termo);
  const filtradas = apis.filter(api => {
    if (!q) return true;
    const hay = normalizarBusca(
      `${api.name} ${api.description || ''} ${(api.functions || []).map(f => f.name).join(' ')}`
    );
    return hay.includes(q);
  }).sort((a, b) => {
    const na = normalizarBusca(a.name);
    const nb = normalizarBusca(b.name);
    const pa = na.startsWith(q) ? 0 : 1;
    const pb = nb.startsWith(q) ? 0 : 1;
    return pa - pb || na.localeCompare(nb);
  }).slice(0, 8);

  apiSuggest.aberto = true;
  apiSuggest.itens = filtradas.map(api => api.name);
  apiSuggest.indice = 0;

  if (!filtradas.length) {
    box.innerHTML = `<div class="api-suggest-empty">Nenhuma API corresponde a “${esc(termo)}”.</div>`;
    box.classList.remove('hidden');
    return;
  }
  box.innerHTML = `
    <div class="api-suggest-head"><span>Acionar API</span><span>↑↓ · Enter escolhe · Esc fecha</span></div>
    ${filtradas.map((api, i) => `
      <button type="button" class="api-suggest-item${i === 0 ? ' ativo' : ''}" role="option"
        data-api-nome="${esc(api.name)}">
        <b>@${esc(api.name)}</b>
        <span class="api-suggest-badge">${api.native ? 'nativa' : 'local'}</span>
        <small>${esc(api.description || 'API interna')}</small>
      </button>`).join('')}`;
  box.classList.remove('hidden');
}

function escolherApiSugestao(nome) {
  const input = $('#messageInput');
  if (!input || !nome) return;
  const ctx = tokenMencao();
  const caret = input.selectionStart ?? input.value.length;
  const inicio = ctx ? ctx.inicio : caret;
  const antes = input.value.slice(0, inicio);
  const depois = input.value.slice(caret);
  input.value = `${antes}@${nome} ${depois}`;
  const pos = antes.length + nome.length + 2;
  input.setSelectionRange(pos, pos);
  fecharApiSuggest();
  autoResizeComposer();
  input.focus();
}

function atualizarSugestaoApi() {
  const ctx = tokenMencao();
  if (!ctx) {
    if (apiSuggest.aberto) fecharApiSuggest();
    return;
  }
  if (apiSuggestTimer !== null) clearTimeout(apiSuggestTimer);
  apiSuggestTimer = setTimeout(() => {
    apiSuggestTimer = null;
    const atual = tokenMencao();
    if (!atual) {
      fecharApiSuggest();
      return;
    }
    renderApiSuggest(atual.termo);
  }, 70);
}

$('#messageInput').addEventListener('input', atualizarSugestaoApi);
$('#messageInput').addEventListener('click', atualizarSugestaoApi);
$('#messageInput').addEventListener('blur', () => setTimeout(() => {
  if (!document.activeElement?.closest?.('#apiSuggest')) fecharApiSuggest();
}, 140));

$('#apiSuggest')?.addEventListener('mousedown', e => {
  const item = e.target.closest('[data-api-nome]');
  if (!item) return;
  e.preventDefault();
  escolherApiSugestao(item.dataset.apiNome);
});

$('#apiSuggest')?.addEventListener('mousemove', e => {
  const item = e.target.closest('[data-api-nome]');
  if (!item) return;
  const itens = [...document.querySelectorAll('#apiSuggest .api-suggest-item')];
  const indice = itens.indexOf(item);
  if (indice >= 0 && indice !== apiSuggest.indice) destacarApiSugestao(indice);
});

$('#messageInput').onkeydown = e => {
  if (apiSuggest.aberto) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      destacarApiSugestao(apiSuggest.indice + (e.key === 'ArrowDown' ? 1 : -1));
      return;
    }
    if ((e.key === 'Enter' || e.key === 'Tab') && apiSuggest.itens.length) {
      e.preventDefault();
      escolherApiSugestao(apiSuggest.itens[apiSuggest.indice]);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      fecharApiSuggest();
      return;
    }
  }
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    $('#chatForm').requestSubmit();
  }
};

/* ---------------- Conversas: seletor, nova conversa e esforço ---------------- */
$('#conversaSelect').onchange = async e => {
  const id = e.target.value;
  if (!id) return;
  await trocarConversa(Number(id));
};

$('#esforcoSeg').addEventListener('click', e => {
  const btn = e.target.closest('[data-esforco]');
  if (!btn) return;
  salvarEsforco(btn.dataset.esforco);
});

/* ---------------- Painel de recursos ---------------- */
(function initRecursosPanel() {
  const painel = $('#recursosPanel');
  if (!painel) return;
  const salvo = localStorage.getItem(RECURSOS_ABERTO_CHAVE);
  setRecursosAberto(salvo === '1', false);
  $('#recursosToggle').onclick = () => setRecursosAberto(!recursosAbertos());
  $('#recursosClose').onclick = () => setRecursosAberto(false);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && recursosAbertos() && !$('#artUiModal')?.open) setRecursosAberto(false);
  });
})();

$$('.suggestion').forEach(b => {
  b.onclick = () => {
    $('#messageInput').value = b.dataset.prompt;
    autoResizeComposer();
    $('#chatForm').requestSubmit();
  };
});

/* Envia uma mensagem de texto como se fosse do usuário. Reutilizado pelo
   formulário, pelos botões "message" da interface rica e pelas sugestões. */
async function enviarMensagem(texto) {
  if (isSending) return;
  const anexosParaEnviar = pendingAttachments.slice();
  let rawMessage = String(texto ?? '').trim();
  if (!rawMessage && anexosParaEnviar.length) {
    rawMessage = 'Analise os documentos anexados e me diga o que encontrou.';
  }
  if (!rawMessage) return;

  // Limpa cartões de erro antigos ao mandar uma mensagem nova.
  for (const [id, job] of trackedJobs.entries()) {
    if (job.status === 'error') trackedJobs.delete(id);
  }

  isSending = true;
  const sendBtn = $('#sendBtn');
  if (sendBtn) sendBtn.disabled = true;

  // Garante uma conversa ativa antes de mandar (no-op quando já existe).
  try { await garantirConversa(); } catch { }

  const input = $('#messageInput');
  if (input) {
    input.value = '';
    autoResizeComposer();
  }
  fecharApiSuggest();

  const voiceUsed = pendingVoiceTranscript;
  pendingVoiceTranscript = '';

  const localJobId = 'local-' + Date.now();
  const metaLocal = {};
  if (voiceUsed) metaLocal.voice = voiceUsed;
  if (anexosParaEnviar.length) metaLocal.anexos = anexosParaEnviar;
  state.messages = [...(state.messages || []), {
    role: 'user',
    content: rawMessage,
    meta: metaLocal,
    created: Date.now() / 1000
  }];
  trackedJobs.set(localJobId, {
    id: localJobId,
    status: 'thinking',
    step: anexosParaEnviar.length ? 'Lendo os documentos anexados...' : 'Pensando na resposta...',
    conversation_id: conversaAtualId()
  });
  render();

  try {
    const started = await api('/api/chat', {
      method: 'POST',
      body: JSON.stringify({
        async: true,
        message: rawMessage,
        display_message: rawMessage,
        voice_transcript: voiceUsed,
        anexos: anexosParaEnviar.map(a => a.id),
        conversation_id: conversaAtualId()
      })
    });
    pendingAttachments = [];
    renderAnexoChips();
    trackedJobs.delete(localJobId);
    if (started.conversation_id != null) state.conversation_id = Number(started.conversation_id);
    trackedJobs.set(started.job_id, {
      id: started.job_id,
      status: started.status,
      step: started.step,
      conversation_id: started.conversation_id ?? conversaAtualId()
    });
    render();
    ensureJobPolling();
  } catch (err) {
    trackedJobs.set(localJobId, {
      id: localJobId,
      status: 'error',
      error: err.message,
      conversation_id: conversaAtualId()
    });
    render();
    showToast(err.message, 'error');
    await refreshErrorCount();
  } finally {
    isSending = false;
    if (sendBtn) sendBtn.disabled = false;
    $('#messageInput')?.focus();
  }
}

$('#chatForm').onsubmit = e => {
  e.preventDefault();
  if (isSending) return;
  const input = $('#messageInput');
  const texto = input.value;
  if (!texto.trim() && !pendingAttachments.length) return;
  enviarMensagem(texto);
};

$('#clearChat').onclick = async () => {
  if (!(state.messages || []).length && trackedJobs.size === 0) {
    showToast('A conversa já está vazia.');
    return;
  }
  const confirmed = await askConfirm(
    'Limpar conversa',
    'Tem certeza de que deseja apagar todo o histórico da conversa atual?',
    'Apagar histórico'
  );
  if (!confirmed) return;
  try {
    limparJobsAcompanhados();
    const id = conversaAtualId();
    const caminho = id != null
      ? `/api/chat?conversation_id=${encodeURIComponent(id)}`
      : '/api/chat';
    await api(caminho, { method: 'DELETE' });
    await load(id != null ? id : undefined);
    showToast('Histórico da conversa apagado.', 'success');
  } catch (e) {
    showToast(e.message, 'error');
    await reportClientError(e.message, e.stack);
  }
};

$('#messages').onclick = async e => {
  const artBtn = e.target.closest('[data-art-action]');
  if (artBtn) {
    await executarArtUiAction(artBtn.dataset.artAction);
    return;
  }

  const copyCodeBtn = e.target.closest('.copy-code');
  if (copyCodeBtn) {
    const code = copyCodeBtn.closest('.code-block')?.querySelector('pre code')?.textContent || '';
    try {
      await navigator.clipboard.writeText(code);
      copyCodeBtn.textContent = 'Copiado!';
      setTimeout(() => { copyCodeBtn.textContent = 'Copiar'; }, 1500);
    } catch {
      showToast('Não foi possível copiar o código.', 'error');
    }
    return;
  }

  const copyMsgBtn = e.target.closest('.copy-msg');
  if (copyMsgBtn) {
    const bodyText = copyMsgBtn.closest('.bubble')?.querySelector('.bubble-body')?.innerText.trim() || '';
    try {
      await navigator.clipboard.writeText(bodyText);
      const label = copyMsgBtn.querySelector('span');
      if (label) {
        label.textContent = 'Copiado!';
        setTimeout(() => { label.textContent = 'Copiar'; }, 1500);
      }
    } catch {
      showToast('Não foi possível copiar a resposta.', 'error');
    }
    return;
  }

  const speakBtn = e.target.closest('.speak');
  if (speakBtn) {
    if (!('speechSynthesis' in window)) {
      showToast('Síntese de voz não disponível neste navegador.', 'error');
      return;
    }
    if (speakingButton === speakBtn && speechSynthesis.speaking) {
      speechSynthesis.cancel();
      speakingButton = null;
      const lbl = speakBtn.querySelector('span');
      if (lbl) lbl.textContent = 'Ouvir';
      return;
    }
    speechSynthesis.cancel();
    if (speakingButton) {
      const prevLbl = speakingButton.querySelector('span');
      if (prevLbl) prevLbl.textContent = 'Ouvir';
    }
    const text = speakBtn.closest('.bubble')?.querySelector('.bubble-body')?.innerText.trim() || '';
    if (!text) return;
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = 'pt-BR';
    speakingButton = speakBtn;
    const lbl = speakBtn.querySelector('span');
    if (lbl) lbl.textContent = 'Parar';
    utterance.onend = utterance.onerror = () => {
      if (lbl) lbl.textContent = 'Ouvir';
      if (speakingButton === speakBtn) speakingButton = null;
    };
    speechSynthesis.speak(utterance);
  }
};

/* ---------------- Ditado por voz (reconhecimento nativo do Windows) -------- */
let ditadoEmAndamento = false;

function definirEstadoVoz(ativo, rotulo = '') {
  const btn = $('#voice');
  if (!btn) return;
  btn.classList.toggle('recording', Boolean(ativo));
  btn.setAttribute('aria-pressed', String(Boolean(ativo)));
  btn.title = ativo ? (rotulo || 'Ouvindo… fale agora') : 'Ditado por voz';
}

function inserirDitado(texto) {
  const limpo = String(texto || '').trim();
  if (!limpo) return;
  pendingVoiceTranscript = (pendingVoiceTranscript ? pendingVoiceTranscript + ' ' : '') + limpo;
  const input = $('#messageInput');
  if (!input) return;
  input.value = (input.value ? input.value.trimEnd() + ' ' : '') + limpo;
  autoResizeComposer();
  input.focus();
}

async function pedirAtivacaoFalaOnline() {
  const confirmou = await askConfirm(
    'Ativar o ditado por voz',
    'O ditado usa o reconhecimento de fala do Windows. Para funcionar, o Windows precisa da opção '
    + '"Reconhecimento de fala online" ativada — o áudio do microfone é enviado aos serviços de '
    + 'fala da Microsoft, como no ditado do próprio Windows (Win+H). Ativar agora?',
    'Ativar e falar'
  );
  if (!confirmou) return false;
  try {
    const d = await api('/api/voz/ativar', { method: 'POST', body: '{}' });
    if (d.ok) {
      showToast(d.mensagem || 'Reconhecimento de fala online ativado.', 'success');
      return true;
    }
    showToast(d.erro || 'Não foi possível ativar a fala online.', 'error');
  } catch (e) {
    showToast(e.message, 'error');
  }
  return false;
}

/* Reserva: se o reconhecimento nativo não estiver disponível, tenta o do
   navegador (funciona em Chrome/Edge fora do WebView2). */
function ditadoPeloNavegador() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return false;
  if (activeRecognition) {
    activeRecognition.stop();
    return true;
  }
  const btn = $('#voice');
  const r = new SR();
  r.lang = 'pt-BR';
  r.interimResults = false;
  activeRecognition = r;
  definirEstadoVoz(true, 'Ouvindo pelo navegador…');
  r.onresult = e => {
    const trecho = e.results?.[0]?.[0]?.transcript || '';
    if (trecho) inserirDitado(trecho);
  };
  r.onerror = e => {
    if (e.error !== 'aborted') {
      showToast(`Erro no ditado por voz: ${e.error}`, 'error');
      reportClientError(`Reconhecimento de voz (navegador): ${e.error}`);
    }
  };
  r.onend = () => {
    activeRecognition = null;
    definirEstadoVoz(false);
  };
  r.start();
  return true;
}

$('#voice').onclick = async () => {
  if (ditadoEmAndamento) return;
  ditadoEmAndamento = true;
  const btn = $('#voice');
  try {
    let status = null;
    try {
      status = await api('/api/voz/status');
    } catch {
      status = null;
    }
    if (!status || !status.ok) {
      if (!ditadoPeloNavegador()) {
        showToast((status && status.erro) || 'Ditado por voz indisponível neste computador.', 'error');
      }
      return;
    }
    if (!status.fala_online) {
      const ativou = await pedirAtivacaoFalaOnline();
      if (!ativou) return;
    }
    const segundos = Number(status.segundos || 12);
    definirEstadoVoz(true, `Ouvindo por até ${segundos}s…`);
    showToast(`Pode falar (até ${segundos} segundos)…`, 'info');
    btn.disabled = true;
    const d = await api('/api/voz/ouvir', {
      method: 'POST',
      body: JSON.stringify({ segundos })
    });
    if (d.ok && d.texto) {
      inserirDitado(d.texto);
      showToast('Ditado reconhecido.', 'success');
    } else if (d.codigo === 'fala_online') {
      const ativou = await pedirAtivacaoFalaOnline();
      if (ativou) showToast('Ativação concluída. Clique no microfone e fale de novo.', 'success');
    } else {
      showToast(d.erro || 'Nenhuma fala reconhecida. Tente de novo.', 'error');
    }
  } catch (e) {
    showToast(`Erro no ditado por voz: ${e.message}`, 'error');
    reportClientError(`Ditado por voz: ${e.message}`, e.stack);
  } finally {
    ditadoEmAndamento = false;
    btn.disabled = false;
    definirEstadoVoz(false);
  }
};

/* ---------------- Memories ---------------- */
$('#memoryForm').onsubmit = async e => {
  e.preventDefault();
  const x = $('#memoryInput');
  const content = x.value.trim();
  if (!content) return;
  try {
    await api('/api/memories', { method: 'POST', body: JSON.stringify({ content }) });
    x.value = '';
    await load();
    showToast('Memória adicionada.', 'success');
  } catch (err) {
    showToast(err.message, 'error');
    await reportClientError(err.message, err.stack);
  }
};

$('#memorySearch').oninput = renderMemories;

$('#memoryList').onclick = async e => {
  const btn = e.target.closest('.delete');
  const id = btn?.dataset.id;
  if (!id) return;
  try {
    await api('/api/memories/' + id, { method: 'DELETE' });
    await load();
    showToast('Memória removida.');
  } catch (err) {
    showToast(err.message, 'error');
    await reportClientError(err.message, err.stack);
  }
};

/* ---------------- Profile & Error Modal ---------------- */
$('#profile').onclick = () => {
  const open = $('#profilePop').classList.toggle('open');
  $('#profile').setAttribute('aria-expanded', String(open));
};

document.addEventListener('click', e => {
  if (!e.target.closest('#profile') && !e.target.closest('#profilePop')) {
    $('#profilePop').classList.remove('open');
    $('#profile').setAttribute('aria-expanded', 'false');
  }
});

$('#errorBell').onclick = showErrorLog;
$('#closeErrorModal').onclick = () => $('#errorModal').close();
$('#dismissErrorModal').onclick = () => $('#errorModal').close();
$('#refreshErrorLog').onclick = showErrorLog;
$('#errorModal').addEventListener('click', e => {
  if (e.target === $('#errorModal')) $('#errorModal').close();
});

/* ---------------- Catalog Modal (Skills & APIs) ---------------- */
function handleCatalogSelection(e) {
  const target = e.target.closest('[data-open-kind][data-open-name]');
  if (!target) return;
  e.stopPropagation();
  openCatalogModal(target.dataset.openKind, target.dataset.openName);
}

function handleCatalogKeydown(e) {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const target = e.target.closest('[data-open-kind][data-open-name]');
  if (!target) return;
  e.preventDefault();
  openCatalogModal(target.dataset.openKind, target.dataset.openName);
}

$('#skillsList').addEventListener('click', handleCatalogSelection);
$('#apisList').addEventListener('click', handleCatalogSelection);
$('#skillsList').addEventListener('keydown', handleCatalogKeydown);
$('#apisList').addEventListener('keydown', handleCatalogKeydown);
$('#catalogModalLinks').addEventListener('click', handleCatalogSelection);

$('#toggleCatalogRaw').onclick = () => {
  showCatalogRaw = !showCatalogRaw;
  $('#toggleCatalogRaw').textContent = showCatalogRaw ? 'Ver formatado' : 'Ver Markdown bruto';
  renderCatalogModalBody();
};

$('#copyCatalogContent').onclick = async () => {
  const text = activeCatalogItem?.item?.content || activeCatalogItem?.item?.description || '';
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    showToast('Conteúdo copiado.', 'success');
  } catch {
    showToast('Não foi possível copiar o conteúdo.', 'error');
  }
};

$('#closeCatalogModal').onclick = () => $('#catalogModal').close();
$('#dismissCatalogModal').onclick = () => $('#catalogModal').close();
$('#catalogModal').addEventListener('click', e => {
  if (e.target === $('#catalogModal')) $('#catalogModal').close();
});

/* ---------------- Modal da interface rica (meta.ui) ---------------- */
if ($('#artUiModal')) {
  $('#closeArtUiModal').onclick = fecharArtUiModal;
  $('#artUiModal').addEventListener('click', async e => {
    if (e.target === $('#artUiModal')) {
      fecharArtUiModal();
      return;
    }
    if (e.target.closest('[data-art-ui-close]')) {
      fecharArtUiModal();
      return;
    }
    const btn = e.target.closest('[data-art-action]');
    if (btn) await executarArtUiAction(btn.dataset.artAction);
  });
}

/* ---------------- Settings: IA, Appearance & Prompts ---------------- */
$('#toggleApiKey').onclick = () => {
  const keyInput = $('#apiKey');
  keyInput.type = keyInput.type === 'password' ? 'text' : 'password';
};

async function persistAiConfig(showNotification = false) {
  if (configSaveTimer !== null) {
    clearTimeout(configSaveTimer);
    configSaveTimer = null;
  }
  const d = {
    provider: $('#provider').value,
    base_url: $('#baseUrl').value.trim(),
    model: $('#model').value
  };
  // Acessando pela rede, a chave não chega até este aparelho. Não enviar vazio
  // para não apagar a chave que está salva no computador do Art.
  const chaveDigitada = $('#apiKey').value.trim();
  if (!(state.config?.api_key_oculta && !chaveDigitada)) {
    d.api_key = chaveDigitada;
  }
  localStorage.setItem('art-ai-config', JSON.stringify(d));
  state.config = { ...state.config, ...d };
  updateStatusIndicators();

  const status = $('#configStatus');
  status.classList.remove('is-error');
  try {
    await api('/api/config', { method: 'POST', body: JSON.stringify(d) });
    configFormDirty = false;
    status.textContent = showNotification
      ? `Conexão ${d.provider} salva.`
      : `Conexão ${d.provider} salva automaticamente.`;
    if (showNotification) showToast('Configurações de IA salvas.', 'success');
  } catch (e) {
    status.classList.add('is-error');
    status.textContent = e.message;
  }
}

function scheduleAiConfigSave() {
  configFormDirty = true;
  if (configSaveTimer !== null) clearTimeout(configSaveTimer);
  configSaveTimer = setTimeout(() => {
    persistAiConfig(false);
  }, 350);
}

$('#provider').onchange = () => {
  const p = $('#provider').value;
  if (defaults[p]) $('#baseUrl').value = defaults[p];
  configFormDirty = true;
  persistAiConfig(false);
};

$('#baseUrl').addEventListener('input', scheduleAiConfigSave);
$('#apiKey').addEventListener('input', scheduleAiConfigSave);
$('#baseUrl').addEventListener('change', () => persistAiConfig(false));
$('#apiKey').addEventListener('change', () => persistAiConfig(false));
$('#model').onchange = () => persistAiConfig(false);

$('#saveConfig').onclick = () => persistAiConfig(true);

$('#refreshModels').onclick = async () => {
  const button = $('#refreshModels');
  const base = $('#baseUrl').value.trim();
  const key = $('#apiKey').value.trim();
  const status = $('#configStatus');
  status.classList.remove('is-error');

  if (!base) {
    status.classList.add('is-error');
    status.textContent = 'Escolha um provedor ou informe a URL base.';
    return;
  }
  if (!key) {
    status.classList.add('is-error');
    status.textContent = 'Informe a chave da API para buscar os modelos.';
    return;
  }

  const currentModel = $('#model').value;
  button.disabled = true;
  button.classList.add('spinning');
  status.textContent = 'Buscando modelos…';

  try {
    const d = await api('/api/models', {
      method: 'POST',
      body: JSON.stringify({ base_url: base, api_key: key })
    });
    if (!d.models || !d.models.length) {
      status.classList.add('is-error');
      status.textContent = 'O provedor não retornou modelos.';
      return;
    }
    const sel = $('#model');
    sel.innerHTML = d.models.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');
    if (d.models.includes(currentModel)) sel.value = currentModel;
    await persistAiConfig(false);
    status.textContent = `${d.models.length} modelos encontrados em ${$('#provider').value} (salvo).`;
  } catch (e) {
    status.classList.add('is-error');
    status.textContent = e.message;
  } finally {
    button.disabled = false;
    button.classList.remove('spinning');
  }
};

$('#theme').onchange = () => setTheme($('#theme').value);
$$('.theme-card').forEach(card => {
  card.onclick = () => setTheme(card.dataset.themeChoice);
});
setTheme(localStorage.getItem('art-theme') || 'claro');

$('#savePrompts').onclick = async () => {
  const o = {};
  $$('#promptEditors .prompt-row').forEach(row => {
    const k = row.querySelector('input').value.trim();
    if (k) o[k] = row.querySelector('textarea').value;
  });
  const status = $('#promptStatus');
  status.classList.remove('is-error');
  try {
    await api('/api/prompts', { method: 'POST', body: JSON.stringify(o) });
    state.prompts = o;
    status.textContent = 'Prompts salvos.';
    showToast('Prompts salvos.', 'success');
  } catch (e) {
    status.classList.add('is-error');
    status.textContent = e.message;
  }
};

$('#addPrompt').onclick = () => {
  $('#promptEditors').insertAdjacentHTML(
    'beforeend',
    '<div class="prompt-row"><input placeholder="Nome do prompt"><textarea placeholder="Instrução para a IA"></textarea><button type="button" class="delete" title="Excluir" aria-label="Excluir prompt">×</button></div>'
  );
  bindPromptDeletes();
};

/* ---------------- Warm Pale Yellow Cursor Trail ---------------- */
(function initCursorTrail() {
  const canvas = $('#cursorTrailCanvas');
  const toggle = $('#cursorTrailToggle');
  if (!canvas) return;

  const savedPref = localStorage.getItem('art-cursor-trail');
  let trailEnabled = savedPref === null ? true : savedPref === 'true';
  if (toggle) {
    toggle.checked = trailEnabled;
    toggle.onchange = () => {
      trailEnabled = toggle.checked;
      localStorage.setItem('art-cursor-trail', String(trailEnabled));
      if (!trailEnabled) {
        points.length = 0;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
      }
    };
  }

  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const points = [];
  let rafId = null;

  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  resize();
  window.addEventListener('resize', resize);

  function draw() {
    ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
    const now = performance.now();
    const isDark = document.body.classList.contains('dark');
    const maxAge = 440;

    for (let i = points.length - 1; i >= 0; i--) {
      const age = now - points[i].t;
      if (age >= maxAge) {
        points.splice(i, 1);
        continue;
      }
      const life = 1 - age / maxAge;
      const radius = 34 + (1 - life) * 18;
      const alpha = (isDark ? 0.08 : 0.16) * life * life;
      const grad = ctx.createRadialGradient(points[i].x, points[i].y, 0, points[i].x, points[i].y, radius);
      grad.addColorStop(0, isDark ? `rgba(225, 198, 108, ${alpha})` : `rgba(246, 224, 128, ${alpha})`);
      grad.addColorStop(1, 'rgba(246, 224, 128, 0)');
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(points[i].x, points[i].y, radius, 0, Math.PI * 2);
      ctx.fill();
    }

    if (points.length > 0) {
      rafId = requestAnimationFrame(draw);
    } else {
      rafId = null;
    }
  }

  document.addEventListener('pointermove', e => {
    if (!trailEnabled || e.pointerType === 'touch') return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const last = points[points.length - 1];
    if (last && Math.hypot(e.clientX - last.x, e.clientY - last.y) < 4) return;
    points.push({ x: e.clientX, y: e.clientY, t: performance.now() });
    if (points.length > 26) points.shift();
    if (!rafId) rafId = requestAnimationFrame(draw);
  }, { passive: true });
})();

/* ---------------- Visualizador do Chromium ---------------- */
let quadrosVisualizador = [];
let indiceQuadro = 0;

function atualizarVisualizador() {
  const quadro = quadrosVisualizador[indiceQuadro];
  if (!quadro) return;
  const img = $('#browserModalImg');
  if (img) img.src = capturaUrl(quadro);
  const host = $('#browserModalHost');
  if (host) host.textContent = hostDe(quadro.url) || 'Navegador do Art';
  const endereco = $('#browserModalUrl');
  if (endereco) endereco.textContent = quadro.url || '';
  const link = $('#browserModalLink');
  if (link) {
    link.href = quadro.url || '#';
    link.classList.toggle('hidden', !quadro.url);
  }
  const faixa = $('#browserModalStrip');
  if (faixa) {
    if (quadrosVisualizador.length > 1) {
      faixa.classList.remove('hidden');
      faixa.innerHTML = quadrosVisualizador.map((q, i) => `
        <button type="button" class="browser-thumb${i === indiceQuadro ? ' active' : ''}"
          data-quadro-indice="${i}" title="${esc(q.rotulo || q.url || '')}">
          <img src="${esc(capturaUrl(q))}" alt="Quadro ${i + 1}" loading="lazy">
        </button>`).join('');
    } else {
      faixa.classList.add('hidden');
      faixa.innerHTML = '';
    }
  }
}

function abrirVisualizador(botao) {
  const modal = $('#browserModal');
  if (!modal || !botao) return;
  let lista = [];
  try {
    lista = JSON.parse(botao.dataset.quadros || '[]');
  } catch {
    lista = [];
  }
  if (!Array.isArray(lista) || !lista.length) {
    lista = [{ id: botao.dataset.abrirQuadro || '', url: '', rotulo: '' }];
  }
  quadrosVisualizador = lista;
  const alvo = botao.dataset.abrirQuadro;
  const achado = lista.findIndex(q => q.id === alvo);
  indiceQuadro = achado >= 0 ? achado : lista.length - 1;
  atualizarVisualizador();
  if (!modal.open && typeof modal.showModal === 'function') modal.showModal();
}

document.addEventListener('click', e => {
  const botao = e.target.closest('[data-abrir-quadro]');
  if (botao) {
    e.preventDefault();
    abrirVisualizador(botao);
    return;
  }
  const mini = e.target.closest('[data-quadro-indice]');
  if (mini) {
    indiceQuadro = Number(mini.dataset.quadroIndice) || 0;
    atualizarVisualizador();
  }
});

if ($('#closeBrowserModal')) $('#closeBrowserModal').onclick = () => $('#browserModal').close();
if ($('#dismissBrowserModal')) $('#dismissBrowserModal').onclick = () => $('#browserModal').close();
if ($('#browserModal')) {
  $('#browserModal').addEventListener('click', e => {
    if (e.target === $('#browserModal')) $('#browserModal').close();
  });
}

/* ---------------- Acesso pela rede (código de 6 dígitos) ---------------- */
function pedirCodigoDeAcesso(info = {}) {
  const modal = $('#accessModal');
  if (!modal || pedindoCodigo) return;
  pedindoCodigo = true;
  const msg = $('#accessMessage');
  if (msg) {
    msg.textContent = 'Este aparelho está entrando no Art pela rede local. '
      + 'Digite o código de 6 dígitos que aparece em Configurações > Ferramentas no computador onde o Art está aberto. '
      + `(${info.apiBase || API_BASE})`;
  }
  const campo = $('#accessCode');
  if (campo) campo.value = '';
  const erro = $('#accessError');
  if (erro) {
    erro.textContent = info.bloqueado
      ? 'Muitas tentativas erradas. Aguarde um minuto e tente de novo.'
      : '';
    erro.classList.toggle('hidden', !info.bloqueado);
  }
  if (typeof modal.showModal === 'function' && !modal.open) modal.showModal();
  setTimeout(() => campo?.focus(), 80);
}

async function confirmarCodigoAcesso() {
  const campo = $('#accessCode');
  const valor = (campo?.value || '').trim();
  const erro = $('#accessError');
  if (!/^\d{4,10}$/.test(valor)) {
    if (erro) {
      erro.textContent = 'Digite só os números do código.';
      erro.classList.remove('hidden');
    }
    return;
  }
  codigoAcesso = valor;
  localStorage.setItem(CODIGO_CHAVE, valor);
  const botao = $('#accessConfirm');
  if (botao) botao.disabled = true;
  try {
    await load();
    if ($('#accessModal').open) $('#accessModal').close();
    showToast('Conectado ao Art.', 'success');
  } catch (e) {
    codigoAcesso = '';
    localStorage.removeItem(CODIGO_CHAVE);
    if (erro) {
      erro.textContent = 'Código incorreto. Confira no computador onde o Art está aberto.';
      erro.classList.remove('hidden');
    }
  } finally {
    if (botao) botao.disabled = false;
  }
}

if ($('#accessConfirm')) $('#accessConfirm').onclick = confirmarCodigoAcesso;
if ($('#accessCode')) {
  $('#accessCode').addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      e.preventDefault();
      confirmarCodigoAcesso();
    }
  });
}
if ($('#accessCancel')) {
  $('#accessCancel').onclick = () => $('#accessModal').close();
}
if ($('#closeAccessModal')) {
  $('#closeAccessModal').onclick = () => $('#accessModal').close();
}
if ($('#accessModal')) {
  $('#accessModal').addEventListener('close', () => { pedindoCodigo = false; });
}

/* ---------------- Ferramentas: Chromium, bibliotecas e permissões ---------------- */
let toolsData = null;
let toolsLoading = false;
let installWatchTimer = null;

const MODULE_LABELS = {
  playwright: { rotulo: 'Playwright — controla o Chromium próprio', pacote: 'playwright' },
  trafilatura: { rotulo: 'Trafilatura — extração de artigos', pacote: 'trafilatura' },
  lxml: { rotulo: 'lxml — leitura rápida de HTML', pacote: 'lxml' },
  bs4: { rotulo: 'BeautifulSoup — leitura de HTML', pacote: 'beautifulsoup4' },
  markdownify: { rotulo: 'Markdownify — HTML para Markdown', pacote: 'markdownify' }
};

function pendingPermissions() {
  return Array.isArray(state.permissoes) ? state.permissoes : [];
}

async function loadTools(silent = false) {
  // Pinta na hora o que já sabemos e atualiza em segundo plano.
  if (toolsData) renderTools();
  if (toolsLoading) return;
  toolsLoading = true;
  try {
    toolsData = await api('/api/ferramentas');
    if (Array.isArray(toolsData.permissoes)) state.permissoes = toolsData.permissoes;
    syncPermissionFab();
    renderTools();
  } catch (e) {
    if (!silent) showToast('Não foi possível carregar as ferramentas.', 'error');
    if ($('#toolsBody')) {
      $('#toolsBody').innerHTML = `<div class="empty-state">${esc(e.message)}</div>`;
    }
  } finally {
    toolsLoading = false;
  }
}

function toolCard(icon, title, subtitle, body, tone = '') {
  return `
    <section class="tool-card ${tone}">
      <header class="tool-card-head">
        <span class="tool-icon" aria-hidden="true">${icon}</span>
        <div>
          <h3>${esc(title)}</h3>
          <p>${esc(subtitle)}</p>
        </div>
      </header>
      <div class="tool-card-body">${body}</div>
    </section>`;
}

function renderTools() {
  const box = $('#toolsBody');
  if (!box || !toolsData) return;
  const a = toolsData.ambiente || {};
  const nav = toolsData.navegador || {};
  const pesq = toolsData.pesquisa || {};
  const auto = toolsData.auto || {};
  const mods = a.modulos || {};
  const python = a.python || {};
  const vendor = a.vendor || {};
  const navegadorUsado = Boolean(auto.usar_navegador);

  const navBadge = nav.pronto
    ? '<span class="think-badge ok">pronto</span>'
    : (nav.playwright
      ? '<span class="think-badge warn">falta baixar</span>'
      : '<span class="think-badge bad">não instalado</span>');

  const navBody = `
    <div class="tool-status-row">
      ${navBadge}
      <span class="tool-muted">${nav.pronto
        ? `${esc(String(nav.tamanho_mb ?? 0))} MB em data/navegador · usado apenas para interagir (mouse/OCR)`
        : 'A leitura de páginas é HTTP puro; o Chromium só entra para interagir (mouse/OCR).'}</span>
    </div>
    ${nav.pronto
      ? `<div class="tool-status-row">
           <button type="button" class="secondary" data-tool-action="testar-navegador">Testar abertura</button>
           <button type="button" class="secondary danger-btn" data-tool-action="remover-chromium">Apagar Chromium</button>
         </div>`
      : `<div class="tool-status-row">
           <button type="button" class="primary" data-tool-action="instalar-chromium">Baixar Chromium próprio</button>
           <span class="tool-muted">Download ≈120 MB, ocupa ≈290 MB em disco, somente na pasta do programa.</span>
         </div>`}
    <p class="tool-note">${esc(pesq.navegador?.chromium || 'Cópia exclusiva do Art, sem perfil pessoal, sem histórico em disco.')}
      O Chromium é usado apenas para interagir (mouse/OCR); a leitura de páginas é feita por HTTP puro.</p>`;

  const ambienteBody = `
    <ul class="tool-list">
      <li><b>Python</b><span>${esc(python.versao || '?')} ${python.congelado ? '(executável empacotado)' : ''}</span></li>
      <li><b>pip</b><span>${a.pip ? 'disponível' : 'indisponível'}</span></li>
      <li><b>Internet (PyPI)</b><span>${a.internet ? 'ok' : 'sem conexão'}</span></li>
      <li><b>Bibliotecas em data/vendor</b><span>${esc(String(vendor.tamanho_mb ?? 0))} MB</span></li>
      <li><b>Gerenciador de programas</b><span>${esc(a.gerenciador_programas || 'nenhum')}</span></li>
      <li><b>Pasta data</b><span>${esc((a.dados && a.dados.caminho) || 'data')}${a.dados && a.dados.fallback_usuario ? ' (pasta do usuário: o local do programa não permitia escrita)' : ''}</span></li>
    </ul>
    <div class="tool-status-row">
      <button type="button" class="secondary" data-tool-action="limpar-vendor">Apagar bibliotecas instaladas</button>
    </div>`;

  const modulosBody = `
    <ul class="tool-list">
      ${Object.entries(MODULE_LABELS).map(([chave, info]) => `
        <li>
          <b>${esc(info.rotulo)}</b>
          <span>
            ${mods[chave]
              ? '<span class="think-badge ok">instalado</span>'
              : `<span class="think-badge">ausente</span> <button type="button" class="link-btn" data-tool-action="instalar-modulo" data-pacote="${esc(info.pacote)}">pedir instalação</button>`}
          </span>
        </li>`).join('')}
    </ul>`;

  const raciocinioBody = `
    <div class="field-grid">
      <label>Esforço de raciocínio
        <select data-tool-setting="esforco">
          <option value="auto"${auto.esforco === 'auto' ? ' selected' : ''}>Automático (recomendado)</option>
          <option value="rapida"${auto.esforco === 'rapida' ? ' selected' : ''}>Sempre rápido</option>
          <option value="padrao"${auto.esforco === 'padrao' ? ' selected' : ''}>Padrão</option>
          <option value="profunda"${auto.esforco === 'profunda' ? ' selected' : ''}>Sempre profundo</option>
        </select>
      </label>
    </div>
    <label class="toggle-row">
      <span>
        <strong>Rascunho interno antes de responder</strong>
        <small>Em pedidos complexos, o Art pensa por escrito, audita e só então responde</small>
      </span>
      <input type="checkbox" data-tool-setting="rascunho" ${auto.rascunho ? 'checked' : ''}>
    </label>
    <label class="toggle-row">
      <span>
        <strong>Pesquisar sozinho assuntos atuais</strong>
        <small>Quando o pedido envolve hoje, preço, versão, notícia ou algo verificável</small>
      </span>
      <input type="checkbox" data-tool-setting="pesquisa_auto" ${auto.pesquisa_auto ? 'checked' : ''}>
    </label>
    <label class="toggle-row">
      <span>
        <strong>Usar o Chromium próprio para interagir (mouse/OCR)</strong>
        <small>${navegadorUsado ? 'Ligado: pode clicar, digitar e ler a tela por OCR' : 'Desligado: a leitura de páginas continua por HTTP puro'}</small>
      </span>
      <input type="checkbox" data-tool-setting="usar_navegador" ${auto.usar_navegador ? 'checked' : ''}>
    </label>
    <div class="tool-status-row">
      <button type="button" class="secondary" data-tool-action="testar-pensamento">Testar raciocínio (grátis)</button>
    </div>`;

  const pesquisaBody = `
    <ul class="tool-list">
      <li><b>Motores em cascata</b><span>${esc((pesq.motores || []).join(' → '))}</span></li>
      <li><b>Cache de buscas</b><span>${esc(String(pesq.cache_itens ?? 0))} consulta(s)</span></li>
      <li><b>Temporários .md</b><span>${esc(String(pesq.temporarios ?? 0))} arquivo(s)</span></li>
    </ul>
    <div class="tool-status-row">
      <button type="button" class="secondary" data-tool-action="limpar-cache">Limpar cache e temporários</button>
    </div>`;

  const instalarBody = `
    <div class="tool-install-row">
      <input type="text" id="toolPipPacote" placeholder="ex.: trafilatura" aria-label="Pacote Python">
      <button type="button" class="secondary" data-tool-action="instalar-pip">Pedir biblioteca Python</button>
    </div>
    <div class="tool-install-row">
      <input type="text" id="toolPrograma" placeholder="ex.: ffmpeg" aria-label="Programa do sistema">
      <button type="button" class="secondary" data-tool-action="instalar-programa">Pedir programa</button>
    </div>
    <p class="tool-note">Todo pedido vira um aviso de permissão. Nada é instalado sem você aprovar.</p>`;

  const rotuloTipo = {
    pip: 'Biblioteca Python', programa: 'Programa do computador',
    chromium: 'Chromium', download: 'Download'
  };
  const acoesTipo = {
    pip: ['Instalar biblioteca', 'Não instalar'],
    programa: ['Instalar programa', 'Não instalar'],
    chromium: ['Baixar Chromium', 'Cancelar'],
    download: ['Baixar arquivo', 'Cancelar']
  };
  const pendentes = pendingPermissions();
  const pendentesBody = pendentes.length
    ? `<p class="tool-note">Pedidos que a IA (ou você) fizeram e que esperam uma decisão.
         Um pedido de <b>programa</b> aparece como “instalar / não instalar”.</p>
       <ul class="tool-list perm-list">${pendentes.map(p => {
      const acoes = acoesTipo[p.tipo] || ['Permitir', 'Recusar'];
      const pedidoPrograma = p.tipo === 'programa';
      return `<li class="perm-item${pedidoPrograma ? ' perm-programa' : ''}">
        <div class="perm-item-head">
          <b>${esc(p.titulo || p.tipo)}</b>
          <span class="think-badge">${esc(rotuloTipo[p.tipo] || p.tipo || 'pedido')}</span>
        </div>
        ${pedidoPrograma ? '<small class="perm-pergunta">programa: instalar / não instalar</small>' : ''}
        <small>${esc(p.alvo || '')}${p.detalhe ? ' — ' + esc(String(p.detalhe).slice(0, 220)) : ''}</small>
        <div class="perm-item-actions">
          <button type="button" class="primary" data-tool-action="permitir-pedido"
            data-perm-id="${esc(p.id)}">${esc(acoes[0])}</button>
          <button type="button" class="secondary" data-tool-action="recusar-pedido"
            data-perm-id="${esc(p.id)}">${esc(acoes[1])}</button>
        </div>
      </li>`;
    }).join('')}</ul>`
    : '<p class="tool-note">Nenhum pedido de permissão esperando.</p>';

  const jobs = (toolsData.instalacoes || []).slice(-4).reverse();
  const jobsBody = jobs.length
    ? `<ul class="tool-list">${jobs.map(j => `<li>
         <b>${esc(j.alvo || j.tipo || 'instalação')}</b>
         <span><span class="think-badge ${j.status === 'ok' ? 'ok' : j.status === 'erro' ? 'bad' : 'warn'}">${esc(j.status)}</span> ${esc((j.etapa || '').slice(0, 120))}</span>
       </li>`).join('')}</ul>`
    : '<p class="tool-note">Nenhuma instalação nesta sessão.</p>';

  const voz = toolsData.voz || {};
  const bandejaInfo = toolsData.bandeja || {};
  const sandboxInfo = a.sandbox || {};
  const sandboxBody = `
    <div class="tool-status-row">
      <span class="think-badge ${sandboxInfo.pronto ? 'ok' : 'warn'}">${sandboxInfo.pronto ? 'sandbox pronto' : 'será criado quando precisar'}</span>
      ${sandboxInfo.pronto
        ? `<span class="tool-muted">Python ${esc(sandboxInfo.versao || '?')} · ${esc(String(sandboxInfo.tamanho_mb ?? 0))} MB · pip ${sandboxInfo.pip ? 'ok' : 'ausente'}${sandboxInfo.origem ? ' · ' + esc(sandboxInfo.origem) : ''}</span>`
        : ''}
    </div>
    <p class="tool-note">${esc(sandboxInfo.pronto
      ? 'Bibliotecas Python e o Chromium são instalados somente neste Python isolado; o Python do Windows/sistema não é usado nem alterado.'
      : (a.python && a.python.congelado
        ? 'No executável, o Art baixa um Python portátil para dentro de data/.venv na primeira vez que precisar instalar algo — nada precisa ser instalado no Windows.'
        : 'Criado automaticamente na primeira instalação. Você também pode preparar agora.'))}</p>
    <code class="tool-code">${esc(sandboxInfo.venv || 'data/.venv')}</code>
    <div class="tool-status-row">
      <button type="button" class="secondary" data-tool-action="preparar-sandbox">${sandboxInfo.pronto ? 'Verificar/reparar sandbox' : 'Preparar sandbox agora'}</button>
      ${sandboxInfo.pronto ? '<button type="button" class="secondary danger-btn" data-tool-action="limpar-sandbox">Apagar sandbox</button>' : ''}
    </div>
    ${sandboxInfo.erro ? `<p class="tool-note">${esc(sandboxInfo.erro)}</p>` : ''}`;

  const vozBody = `
    <div class="tool-status-row">
      <span class="think-badge ${voz.ok ? 'ok' : 'bad'}">${voz.ok ? 'reconhecimento disponível' : 'indisponível'}</span>
      <span class="think-badge ${voz.fala_online ? 'ok' : 'warn'}">${voz.fala_online ? 'fala online ativa' : 'fala online desligada'}</span>
      <span class="tool-muted">${esc(voz.idioma || 'pt-BR')} · até ${esc(String(voz.segundos || 12))}s</span>
    </div>
    <p class="tool-note">${esc(voz.aviso || voz.erro || 'Usa o reconhecimento de fala nativo do Windows, com o microfone do computador — sem depender do navegador.')}</p>
    <div class="tool-status-row">
      ${voz.ok && !voz.fala_online ? '<button type="button" class="primary" data-tool-action="ativar-fala">Ativar fala online do Windows</button>' : ''}
      <button type="button" class="secondary" data-tool-action="testar-voz">Testar ditado (6s)</button>
    </div>
    <p class="tool-note">Minimizar janela: ${bandejaInfo.ok && bandejaInfo.ligada ? 'vai para os ícones ocultos (bandeja)' : (bandejaInfo.ligada ? 'bandeja indisponível: ' + esc(bandejaInfo.erro || '') : 'desativada em config.ini')}
      · ícone em <code>data/icon.ico</code></p>`;

  const rede = toolsData.rede || {};  const urlsRede = Array.isArray(rede.urls) ? rede.urls : [];
  const soLocal = ['127.0.0.1', 'localhost', '::1', '::'].includes(String(rede.host || ''));
  const redeBody = `
    <ul class="tool-list">
      <li><b>Escutando em</b><span>${esc(rede.host || '0.0.0.0')}:${esc(String(rede.porta_ui || ''))}</span></li>
      ${soLocal
        ? '<li><b>Outros aparelhos</b><span>bloqueado: host=127.0.0.1 no config.ini</span></li>'
        : (urlsRede.length
          ? urlsRede.map(u => `<li><b>${esc(u)}</b><span><button type="button" class="link-btn" data-copiar="${esc(u)}">copiar</button></span></li>`).join('')
          : '<li><b>Endereços</b><span>nenhum IP de rede encontrado</span></li>')}
      <li><b>Código de acesso</b><span class="tool-codigo">${rede.codigo ? esc(rede.codigo) : '—'}</span></li>
    </ul>
    ${rede.codigo
      ? `<div class="tool-status-row">
           <button type="button" class="secondary" data-tool-action="novo-codigo">Gerar novo código</button>
           <button type="button" class="secondary" data-tool-action="copiar-codigo">Copiar código</button>
         </div>`
      : '<p class="tool-note">Este aparelho está conectado pela rede: o código só aparece no computador onde o Art roda.</p>'}
    <label class="toggle-row">
      <span>
        <strong>Exigir código fora deste PC</strong>
        <small>Protege a conversa e a chave da IA de quem estiver na mesma rede</small>
      </span>
      <input type="checkbox" data-rede-setting="exigir_codigo" ${rede.exigir_codigo ? 'checked' : ''}>
    </label>
    <p class="tool-note">Abra um dos endereços acima no celular, na mesma rede Wi-Fi. Se não abrir, libere as portas ${esc(String(rede.porta_ui || 8766))} e ${esc(String(rede.porta_api || 8765))} no firewall do Windows.</p>`;

  box.innerHTML = [
    toolCard('📱', 'Acesso pela rede', 'Abra o Art no celular ou em outro PC da mesma rede.', redeBody),
    toolCard('🧠', 'Como o Art pensa', 'O esforço é medido sem gastar token; o rascunho só aparece quando compensa.', raciocinioBody),
    toolCard('🌐', 'Chromium próprio', 'Usado apenas para interagir (mouse/OCR); a leitura de páginas é HTTP puro.', navBody),
    toolCard('🔎', 'Pesquisa na internet', 'Busca HTTP em cascata, multi-rodada e guiada pelo esforço escolhido.', pesquisaBody),
    toolCard('📦', 'Instalar o que falta', 'Bibliotecas Python e programas do sistema, sempre com sua permissão.', instalarBody),
    toolCard('🐍', 'Python sandbox (.venv)', 'Python isolado dentro de data/.venv; nada é instalado no Windows.', sandboxBody),
    toolCard('⚙️', 'Ambiente', 'O que o Art encontrou no computador.', ambienteBody),
    toolCard('🧩', 'Bibliotecas opcionais', 'Recursos extras que melhoram a extração e a automação.', modulosBody),
    toolCard('🔐', 'Permissões pendentes', 'Pedidos da IA (instalar programa, biblioteca...) esperando sua decisão.', pendentesBody),
    toolCard('🎙️', 'Ditado por voz', 'Reconhecimento de fala nativo do Windows, com o microfone do computador.', vozBody),
    toolCard('🛠️', 'Instalações recentes', 'Acompanhamento do que foi executado.', jobsBody)
  ].join('');
}

async function requestInstall(payload) {
  try {
    const d = await api('/api/ferramentas/instalar', { method: 'POST', body: JSON.stringify(payload) });
    if (d.pedido) {
      state.permissoes = [...pendingPermissions().filter(p => p.id !== d.pedido.id), d.pedido];
      syncPermissoes(true);
      return;
    }
    if (d.job_id) {
      watchInstall(d.job_id);
      return;
    }
    const erro = d.status === 'indisponivel' || d.status === 'sem_internet' || d.status === 'invalido';
    showToast(d.mensagem || d.erro || 'Nada a instalar.', erro ? 'error' : 'info');
    await loadTools(true);
  } catch (e) {
    showToast(e.message, 'error');
  }
}

function watchInstall(jobId, aoTerminar = null) {
  if (installWatchTimer !== null) {
    clearTimeout(installWatchTimer);
    installWatchTimer = null;
  }
  showToast('Instalação iniciada…');
  const prog = $('#permissionProgress');
  if (prog) {
    prog.classList.remove('hidden');
    prog.innerHTML = '<strong>Preparando…</strong>';
  }
  const tick = async () => {
    try {
      const d = await api('/api/ferramentas/jobs/' + encodeURIComponent(jobId));
      const job = d.job || {};
      if (prog) {
        prog.classList.remove('hidden');
        const ultimas = (job.saida || []).slice(-5).map(s => s.texto).join('\n');
        prog.innerHTML = `<strong>${esc(job.etapa || 'Instalando…')}</strong><pre class="install-log">${esc(ultimas)}</pre>`;
      }
      if (job.status === 'rodando') {
        installWatchTimer = setTimeout(tick, 1000);
        return;
      }
      installWatchTimer = null;
      if (job.status === 'ok') showToast('Instalação concluída.', 'success');
      else showToast(job.erro || 'A instalação falhou.', 'error');
      if (prog) { prog.classList.add('hidden'); prog.innerHTML = ''; }
      await loadTools(true);
      try { await load(conversaAtualId() ?? undefined); } catch { }
      if (typeof aoTerminar === 'function') aoTerminar();
    } catch {
      installWatchTimer = setTimeout(tick, 1600);
    }
  };
  tick();
}

function mesmaPermissao(p, id) {
  return p != null && id != null && String(p.id) === String(id);
}

function renderPermissionFab() {
  syncPermissionFab();
}

function syncPermissionFab() {
  const fab = $('#permissionFab');
  if (!fab) return;
  const pendentes = pendingPermissions();
  const total = pendentes.length;
  fab.classList.toggle('hidden', total === 0);
  fab.classList.toggle('pulsando', total > 0);
  const contador = $('#permissionFabCount');
  if (contador) contador.textContent = String(total);
  fab.setAttribute('aria-label', total
    ? `${total} permiss${total === 1 ? 'ão pendente' : 'ões pendentes'}`
    : 'Permissões pendentes');
  fab.title = total
    ? `${total} pedido${total === 1 ? '' : 's'} de permissão esperando`
    : 'Permissões pendentes';
}

/* Lista TODOS os pedidos pendentes, cada um com Permitir/Recusar. */
function renderPermissionList() {
  const box = $('#permissionList');
  if (!box) return;
  const modal = $('#permissionModal');
  const pendentes = pendingPermissions();
  const atual = modal?.dataset.pedidoId || null;
  box.classList.toggle('hidden', !pendentes.length);
  const html = pendentes.map(p => {
    const selecionado = mesmaPermissao(p, atual);
    return `
      <div class="permission-item${selecionado ? ' atual' : ''}" data-perm-item="${esc(String(p.id))}">
        <div class="permission-item-top">
          <b>${esc(p.titulo || p.tipo || 'Permissão')}</b>
          ${p.tipo ? `<span class="permission-tag">${esc(p.tipo)}</span>` : ''}
        </div>
        ${p.alvo ? `<small class="permission-alvo">${esc(p.alvo)}</small>` : ''}
        <div class="permission-item-actions">
          <button type="button" class="secondary" data-perm-id="${esc(String(p.id))}"
            data-perm-decision="0">Recusar</button>
          <button type="button" class="primary" data-perm-id="${esc(String(p.id))}"
            data-perm-decision="1">Permitir</button>
        </div>
      </div>`;
  }).join('');
  if (box.dataset.assinatura !== html) {
    box.dataset.assinatura = html;
    box.innerHTML = html;
  }
}

function openPermissionModal(pedido) {
  const modal = $('#permissionModal');
  if (!modal || !pedido) return;
  $('#permissionTitle').textContent = pedido.titulo || 'Permissão necessária';
  $('#permissionDetail').textContent = pedido.detalhe || '';
  const lembrar = $('#permissionRemember');
  if (lembrar) lembrar.checked = false;
  const fila = pendingPermissions().filter(p => !mesmaPermissao(p, pedido.id));
  const q = $('#permissionQueue');
  if (q) {
    // A lista completa já aparece acima; a fila fica como resumo compacto.
    q.classList.add('hidden');
    q.innerHTML = '';
  }
  const count = $('#permissionCount');
  if (count) {
    const total = pendingPermissions().length;
    count.textContent = fila.length
      ? `${total} pedido${total === 1 ? '' : 's'} pendente${total === 1 ? '' : 's'} · ${fila.length} além deste`
      : `${total} pedido${total === 1 ? '' : 's'} pendente${total === 1 ? '' : 's'}`;
  }
  modal.dataset.pedidoId = pedido.id;
  renderPermissionList();
  if (!modal.open && typeof modal.showModal === 'function') modal.showModal();
}

function syncPermissoes(force = false) {
  const modal = $('#permissionModal');
  const pend = pendingPermissions();
  syncPermissionFab();
  if (!modal) return;
  if (!pend.length) {
    renderPermissionList();
    if (modal.open) modal.close();
    return;
  }
  const atual = modal.open ? modal.dataset.pedidoId : null;
  const alvo = pend.find(p => mesmaPermissao(p, atual)) || pend[0];
  if (!modal.open || !pend.some(p => mesmaPermissao(p, atual))) {
    openPermissionModal(alvo);
  } else if (force) {
    openPermissionModal(alvo);
  } else {
    renderPermissionList();
  }
}

async function answerPermission(aprovado, idAlvo = null) {
  const modal = $('#permissionModal');
  const id = idAlvo != null ? idAlvo : modal?.dataset.pedidoId;
  if (id == null) return;
  const lembrar = Boolean($('#permissionRemember')?.checked);
  const aceitar = $('#permissionAccept');
  const recusar = $('#permissionReject');
  if (aceitar) aceitar.disabled = true;
  if (recusar) recusar.disabled = true;
  modal?.querySelectorAll('[data-perm-id]').forEach(b => { b.disabled = true; });
  try {
    const d = await api('/api/ferramentas/aprovar', {
      method: 'POST',
      body: JSON.stringify({ id, aprovado, lembrar })
    });
    state.permissoes = pendingPermissions().filter(p => !mesmaPermissao(p, id));
    syncPermissionFab();
    renderPermissionList();
    if (d.job_id) {
      $('#permissionTitle').textContent = 'Instalando…';
      $('#permissionDetail').textContent = 'Acompanhe o progresso abaixo. Você pode fechar esta janela; a instalação continua.';
      aceitar?.classList.add('hidden');
      recusar?.classList.add('hidden');
      watchInstall(d.job_id, () => {
        aceitar?.classList.remove('hidden');
        recusar?.classList.remove('hidden');
        syncPermissoes(true);
      });
      return;
    }
    showToast(d.mensagem || 'Pedido respondido.', aprovado ? 'success' : 'info');
    await loadTools(true);
    syncPermissoes(true);
  } catch (e) {
    showToast(e.message, 'error');
    renderPermissionList();
  } finally {
    if (aceitar) aceitar.disabled = false;
    if (recusar) recusar.disabled = false;
    modal?.querySelectorAll('[data-perm-id]').forEach(b => { b.disabled = false; });
  }
}

/* Poll silencioso: mantém o FAB e o modal sincronizados sem repetir toast. */
async function pollPermissoes() {
  if (semAcesso || document.hidden) return;
  try {
    const d = await api('/api/ferramentas');
    toolsData = d;
    const antes = new Set(pendingPermissions().map(p => String(p.id)));
    const pend = Array.isArray(d.permissoes) ? d.permissoes : [];
    const novas = pend.filter(p => !antes.has(String(p.id)));
    state.permissoes = pend;
    syncPermissionFab();
    if (currentPage === 'settings' && !$('#ferramentas')?.classList.contains('hidden')) renderTools();
    const modal = $('#permissionModal');
    if (novas.length) {
      if (currentPage !== 'chat') {
        showToast(`Permissão pendente: ${novas[0].titulo || novas[0].tipo || 'pedido'}`, 'warn');
      }
      syncPermissoes(true);
    } else if (modal?.open) {
      syncPermissoes(false);
    } else {
      renderPermissionList();
    }
  } catch { }
}

if ($('#permissionAccept')) $('#permissionAccept').onclick = () => answerPermission(true);
if ($('#permissionReject')) $('#permissionReject').onclick = () => answerPermission(false);
if ($('#permissionFab')) {
  $('#permissionFab').onclick = () => {
    if (pendingPermissions().length) syncPermissoes(true);
  };
}
if ($('#permissionList')) {
  $('#permissionList').addEventListener('click', e => {
    const botao = e.target.closest('[data-perm-id][data-perm-decision]');
    if (botao) {
      answerPermission(botao.dataset.permDecision === '1', botao.dataset.permId);
      return;
    }
    const item = e.target.closest('[data-perm-item]');
    if (!item) return;
    const pedido = pendingPermissions().find(p => String(p.id) === item.dataset.permItem);
    if (pedido) openPermissionModal(pedido);
  });
}
if ($('#closePermissionModal')) $('#closePermissionModal').onclick = () => $('#permissionModal').close();
if ($('#permissionModal')) {
  $('#permissionModal').addEventListener('click', e => {
    if (e.target === $('#permissionModal')) $('#permissionModal').close();
  });
}
setInterval(pollPermissoes, 15000);

async function salvarPreferenciaFerramenta(chave, valor) {
  try {
    await api('/api/config', { method: 'POST', body: JSON.stringify({ [chave]: valor }) });
    if (toolsData?.auto) toolsData.auto[chave] = valor;
    showToast('Preferência salva.', 'success');
    renderTools();
  } catch (e) {
    showToast(e.message, 'error');
  }
}

if ($('#toolsBody')) {
  $('#toolsBody').addEventListener('click', async e => {
    const copiar = e.target.closest('[data-copiar]');
    if (copiar) {
      try {
        await navigator.clipboard.writeText(copiar.dataset.copiar);
        showToast('Endereço copiado.', 'success');
      } catch {
        showToast('Não foi possível copiar.', 'error');
      }
      return;
    }
    const btn = e.target.closest('[data-tool-action]');
    if (!btn) return;
    const acao = btn.dataset.toolAction;
    if (acao === 'novo-codigo') {
      const ok = await askConfirm('Gerar novo código', 'Os aparelhos já conectados vão precisar digitar o código novo. Continuar?', 'Gerar');
      if (!ok) return;
      try {
        const d = await api('/api/rede/novo-codigo', { method: 'POST', body: '{}' });
        if (d.codigo) codigoAcesso = d.codigo;
        localStorage.setItem(CODIGO_CHAVE, d.codigo || '');
        showToast('Novo código gerado: ' + (d.codigo || ''), 'success');
        await loadTools(true);
      } catch (err) { showToast(err.message, 'error'); }
      return;
    }
    if (acao === 'copiar-codigo') {
      const codigo = (toolsData?.rede?.codigo || '').trim();
      if (!codigo) return;
      try {
        await navigator.clipboard.writeText(codigo);
        showToast('Código copiado.', 'success');
      } catch {
        showToast('Não foi possível copiar.', 'error');
      }
      return;
    }
    if (acao === 'instalar-chromium') return requestInstall({ tipo: 'chromium' });
    if (acao === 'remover-chromium') {
      const ok = await askConfirm('Apagar Chromium', 'Isso libera espaço e o Art volta ao modo leve de leitura. Continuar?', 'Apagar');
      if (!ok) return;
      try {
        const d = await api('/api/ferramentas/limpar-chromium', { method: 'POST', body: '{}' });
        showToast(`Chromium removido (${d.liberado_mb} MB liberados).`, 'success');
        await loadTools(true);
        await load();
      } catch (err) { showToast(err.message, 'error'); }
      return;
    }
    if (acao === 'testar-navegador') {
      btn.disabled = true;
      const antes = btn.textContent;
      btn.textContent = 'Abrindo…';
      try {
        const d = await api('/api/search', { method: 'POST', body: JSON.stringify({ query: 'exemplo', usar_navegador: true, max_fontes: 1 }) });
        showToast(`Navegador respondeu: ${d.status}.`, 'success');
      } catch (err) {
        showToast('O navegador não abriu: ' + err.message, 'error');
      } finally {
        btn.disabled = false;
        btn.textContent = antes;
      }
      return;
    }
    if (acao === 'instalar-pip') {
      const pacote = ($('#toolPipPacote')?.value || '').trim();
      if (!pacote) { showToast('Digite o nome do pacote.', 'error'); return; }
      return requestInstall({ tipo: 'pip', pacote, motivo: 'pedido na aba Ferramentas' });
    }
    if (acao === 'instalar-programa') {
      const nome = ($('#toolPrograma')?.value || '').trim();
      if (!nome) { showToast('Digite o nome do programa.', 'error'); return; }
      return requestInstall({ tipo: 'programa', nome, motivo: 'pedido na aba Ferramentas' });
    }
    if (acao === 'instalar-modulo') {
      const pacote = btn.dataset.pacote;
      return requestInstall({ tipo: 'pip', pacote, motivo: 'recurso opcional da pesquisa' });
    }
    if (acao === 'limpar-cache') {
      try {
        const d = await api('/api/ferramentas/limpar-cache', { method: 'POST', body: '{}' });
        showToast(`Cache limpo (${d.temporarios || 0} temporários).`, 'success');
        await loadTools(true);
      } catch (err) { showToast(err.message, 'error'); }
      return;
    }
    if (acao === 'limpar-vendor') {
      const ok = await askConfirm('Apagar bibliotecas instaladas', 'As bibliotecas em data/vendor serão removidas. O Art pode pedir para instalá-las de novo depois. Continuar?', 'Apagar');
      if (!ok) return;
      try {
        await api('/api/ferramentas/limpar-vendor', { method: 'POST', body: '{}' });
        showToast('Bibliotecas removidas.', 'success');
        await loadTools(true);
      } catch (err) { showToast(err.message, 'error'); }
      return;
    }
    if (acao === 'preparar-sandbox') {
      btn.disabled = true;
      const rotuloAntes = btn.textContent;
      btn.textContent = 'Preparando (pode baixar Python)…';
      showToast('Preparando o Python sandbox em data/.venv…', 'info');
      try {
        const d = await api('/api/sandbox/preparar', { method: 'POST', body: '{}' });
        if (d.ok) showToast(d.mensagem || 'Python sandbox pronto.', 'success');
        else showToast(d.erro || 'Não foi possível preparar o Python sandbox.', 'error');
        await loadTools(true);
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        btn.disabled = false;
        btn.textContent = rotuloAntes;
      }
      return;
    }
    if (acao === 'limpar-sandbox') {
      const ok = await askConfirm(
        'Apagar Python sandbox',
        'O Python sandbox (data/.venv), incluindo as bibliotecas instaladas nele, será apagado. O Art recria quando precisar. Continuar?',
        'Apagar sandbox'
      );
      if (!ok) return;
      try {
        const d = await api('/api/sandbox/limpar', { method: 'POST', body: '{}' });
        showToast(d.mensagem || 'Python sandbox removido.', 'success');
        await loadTools(true);
        try { state = await api('/api/state'); render(); } catch { }
      } catch (err) {
        showToast(err.message, 'error');
      }
      return;
    }
    if (acao === 'permitir-pedido' || acao === 'recusar-pedido') {
      const idPedido = btn.dataset.permId;
      if (!idPedido) return;
      const aprovado = acao === 'permitir-pedido';
      btn.disabled = true;
      try {
        const d = await api('/api/ferramentas/aprovar', {
          method: 'POST',
          body: JSON.stringify({ id: idPedido, aprovado, lembrar: false })
        });
        state.permissoes = pendingPermissions().filter(p => p.id !== idPedido);
        showToast(d.mensagem || (aprovado ? 'Permissão concedida.' : 'Pedido recusado.'),
          aprovado ? 'success' : 'info');
        if (d.job_id) watchInstall(d.job_id);
        await loadTools(true);
        try { state = await api('/api/state'); render(); } catch { }
        syncPermissoes(true);
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        btn.disabled = false;
      }
      return;
    }
    if (acao === 'ativar-fala') {
      btn.disabled = true;
      try {
        const d = await api('/api/voz/ativar', { method: 'POST', body: '{}' });
        if (d.ok) showToast(d.mensagem || 'Fala online ativada.', 'success');
        else showToast(d.erro || 'Não foi possível ativar a fala online.', 'error');
        await loadTools(true);
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        btn.disabled = false;
      }
      return;
    }
    if (acao === 'testar-voz') {
      btn.disabled = true;
      const rotuloAnterior = btn.textContent;
      btn.textContent = 'Ouvindo… fale agora';
      try {
        const d = await api('/api/voz/ouvir', {
          method: 'POST',
          body: JSON.stringify({ segundos: 6 })
        });
        if (d.ok && d.texto) showToast('Reconhecido: ' + d.texto, 'success');
        else showToast(d.erro || 'Nenhuma fala reconhecida.', 'error');
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        btn.disabled = false;
        btn.textContent = rotuloAnterior;
        await loadTools(true);
      }
      return;
    }
    if (acao === 'abrir-permissao') {
      const pend = pendingPermissions();
      if (pend.length) openPermissionModal(pend[0]);
      return;
    }
    if (acao === 'testar-pensamento') {
      btn.disabled = true;
      const antes = btn.textContent;
      btn.textContent = 'Testando…';
      try {
        const d = await api('/api/pensamento/teste');
        const nomes = Object.entries(d).map(([k, v]) => `${k}: ${v.ok ? 'ok' : 'falhou'}`).join(' · ');
        showToast(nomes, d.esforco?.ok ? 'success' : 'error');
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        btn.disabled = false;
        btn.textContent = antes;
      }
      return;
    }
  });

  $('#toolsBody').addEventListener('change', async e => {
    const redeAlvo = e.target.closest('[data-rede-setting]');
    if (redeAlvo) {
      try {
        await api('/api/rede/exigir-codigo', {
          method: 'POST',
          body: JSON.stringify({ ligado: redeAlvo.checked })
        });
        showToast(redeAlvo.checked
          ? 'Código obrigatório fora deste PC.'
          : 'Atenção: qualquer aparelho da rede pode entrar sem código.', redeAlvo.checked ? 'success' : 'error');
        await loadTools(true);
      } catch (err) {
        showToast(err.message, 'error');
        redeAlvo.checked = !redeAlvo.checked;
      }
      return;
    }
    const alvo = e.target.closest('[data-tool-setting]');
    if (!alvo) return;
    const chave = alvo.dataset.toolSetting;
    const valor = alvo.type === 'checkbox' ? (alvo.checked ? '1' : '0') : alvo.value;
    salvarPreferenciaFerramenta(chave, valor);
  });
}

/* ---------------- Global Errors & Init ---------------- */
document.body.classList.add('pagina-chat');
window.addEventListener('error', e => {
  reportClientError(`${e.message} (${e.filename}:${e.lineno}:${e.colno})`, e.error?.stack || '');
});
window.addEventListener('unhandledrejection', e => {
  reportClientError(`Promise rejeitada: ${e.reason?.message || e.reason}`, e.reason?.stack || '');
});

try {
  const cachedCfg = JSON.parse(localStorage.getItem('art-ai-config') || 'null');
  if (cachedCfg && typeof cachedCfg === 'object') {
    state.config = cachedCfg;
    applyAiConfigToForm(cachedCfg, true);
    updateStatusIndicators();
  }
} catch {}

async function loadWithRetry(attempts = 6) {
  for (let i = 0; i < attempts; i++) {
    try {
      await load(true);
      return;
    } catch (e) {
      if (e.requerCodigo) return;
      if (i === attempts - 1) throw e;
      await new Promise(r => setTimeout(r, 250));
    }
  }
}

loadWithRetry().catch(e => {
  if (e.requerCodigo) return;
  console.error(e);
  reportClientError(`Falha ao iniciar a interface: ${e.message}`, e.stack);
});

window.addEventListener('beforeunload', () => {
  if (configFormDirty) {
    const d = {
      provider: $('#provider').value,
      base_url: $('#baseUrl').value.trim(),
      model: $('#model').value
    };
    const chaveDigitada = $('#apiKey').value.trim();
    if (!(state.config?.api_key_oculta && !chaveDigitada)) {
      d.api_key = chaveDigitada;
    }
    localStorage.setItem('art-ai-config', JSON.stringify(d));
    const cabecalhos = { 'Content-Type': 'application/json' };
    if (codigoAcesso) cabecalhos['X-Art-Codigo'] = codigoAcesso;
    fetch(API_BASE + '/api/config', {
      method: 'POST',
      headers: cabecalhos,
      body: JSON.stringify(d),
      keepalive: true
    }).catch(() => {});
  }
});
setInterval(refreshErrorCount, 15000);
