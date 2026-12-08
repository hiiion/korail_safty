'use strict';
/* 부적합 관리 (아티팩트 renderNgMgmt 이전) — 확정 이후에도 개선조치 수정 가능, 변경은 서버에서 이력 기록 */
(function () {
  const F = { status: '', risk: '', q: '', overdue: '', repeat: '' };
  let D = null; let timer = null;
  const params = new URLSearchParams(location.search);
  ['status', 'risk', 'overdue', 'repeat'].forEach(k => { if (params.get(k)) F[k] = params.get(k); });
  $$('[data-nf]').forEach(el => { const k = el.dataset.nf; if (el.type === 'checkbox') el.checked = F[k] === '1'; else el.value = F[k]; });

  function photos(ids, name, editable) {
    if (!ids.length) return '';
    return `<div class="photos">${ids.map((id, i) => `<div class="ph"><img class="zoom" src="${thumbUrl(id)}" data-full="${photoUrl(id)}" alt="${name} 사진 ${i + 1}" loading="lazy">${editable ? `<button type="button" class="x" data-act="ph-del" data-photo="${id}" aria-label="사진 삭제">✕</button>` : ''}</div>`).join('')}</div>`;
  }
  function card(x) {
    const g = x.ng, si = stIdx(g.status), can = x.can_action;
    return `<div class="ngc ${si === 2 ? 'done' : si === 1 ? 'inprog' : ''}" data-item="${x.item_id}">
      <div class="hd"><span class="risk ${esc(g.risk)}">위험도 ${RISK[g.risk] || '-'}</span><span class="st s${si}">${ST[g.status]}</span>${x.overdue ? '<span class="chip ng">⏰ 기한 초과</span>' : ''}${x.repeat ? '<span class="chip warn">🔁 반복 지적</span>' : ''}<span class="chip">${esc(x.report_no || x.status_label)}</span></div>
      <div class="ttl">${esc(x.name)}</div>
      <dl class="kv"><dt>점검</dt><dd>${esc(x.date)} · ${esc(x.place)} · ${esc(x.cat)}</dd><dt>부적합 내용</dt><dd>${esc(g.content)}</dd><dt>발생 원인</dt><dd>${esc(g.cause)}</dd><dt>개선조치</dt><dd>${esc(g.action)}</dd><dt>담당자</dt><dd>${esc(g.owner)}</dd><dt>조치 예정일</dt><dd>${esc(g.due)}</dd>${g.done_date && g.status === 'done' ? `<dt>조치 완료일</dt><dd>${esc(g.done_date)}</dd>` : ''}</dl>
      ${can ? `<div class="field"><label class="f">조치 상태 변경</label><div class="seg">${ST_ORDER.map(s => `<button type="button" data-act="ng-status" data-v="${s}" class="${g.status === s ? 'on' : ''}">${ST[s]}</button>`).join('')}</div></div>` : ''}
      <div class="compare"><div><h5>개선 전</h5>${photos(x.before, '개선 전', false) || '<p class="hint">사진 없음</p>'}</div>
        <div><h5>개선 후</h5>${photos(x.after, '개선 후', can) || '<p class="hint">사진 없음</p>'}${Uploads.html(x.item_id, 'action')}${can ? `<div class="ext"><button class="btn sm" type="button" data-act="ph-add" data-cam="1">📷 촬영</button><button class="btn sm" type="button" data-act="ph-add">🖼 갤러리</button></div>` : ''}</div></div>
      <div class="ext">${can ? '<button class="btn sm outline" type="button" data-act="ng-edit">✏️ 조치 내용 수정</button>' : ''}<a class="btn sm" href="/inspections/${encodeURIComponent(x.insp_id)}/report?mode=latest">보고서 보기 ›</a></div>
    </div>`;
  }
  async function load() {
    const p = new URLSearchParams(); Object.entries(F).forEach(([k, v]) => { if (v) p.set(k, v); });
    let r;
    try { r = await api('GET', '/api/ng?' + p.toString()); } catch (e) { $('#ngList').innerHTML = '<div class="notice danger">서버에 연결할 수 없습니다.</div>'; return; }
    if (!r.ok) { $('#ngList').innerHTML = `<div class="notice danger">${esc(errMsg(r))}</div>`; return; }
    D = r.data; render();
  }
  function render() {
    const s = D.status;
    $('#ngKpis').innerHTML = `<div class="kpi ng"><div class="lab">미조치</div><div class="val">${s.todo}</div></div><div class="kpi warn"><div class="lab">조치 중</div><div class="val">${s.in_progress}</div><div class="foot">미완료 합계 ${D.undone}</div></div><div class="kpi ok"><div class="lab">조치 완료</div><div class="val">${s.done}</div><div class="foot">완료율 ${fmtPct(D.done_rate)}</div></div><div class="kpi od"><div class="lab">기한 초과</div><div class="val">${D.overdue}</div></div>`;
    $('#nfCount').textContent = D.items.length + '건 표시';
    $('#ngList').innerHTML = D.items.length ? D.items.map(card).join('') : '<div class="empty card"><span class="ic">🔍</span>조건에 해당하는 부적합 사항이 없습니다.</div>';
    applyWidths($('#ngList'));
  }
  const find = el => { const c = el.closest('[data-item]'); return c && D.items.find(x => x.item_id === +c.dataset.item); };
  async function patch(x, body, msg) {
    const r = await apiOk('PATCH', `/api/items/${x.item_id}/action`, body);
    if (r) { if (r.data.auto_done_date) toast('조치 완료일을 오늘 날짜로 입력했습니다.'); toast(msg, 'ok'); await load(); }
  }
  Uploads.onChange = u => { if (u && u.itemId === 'after') { renderAfter(); return; } if (D) render(); };

  /* ---------- 개선 후 사진함: 사진을 한꺼번에 올리면 개선 전 사진과 비교해 항목을 제안 ---------- */
  let A = null;
  const sThumb = id => `/inbox-photos/${id}/thumb`, sFull = id => `/inbox-photos/${id}`;
  async function loadAfter() {
    try { const r = await api('GET', '/api/after-inbox'); if (r.ok) { A = r.data; renderAfter(); } } catch (e) { /* 보조 기능 */ }
  }
  function renderAfter() {
    const el = $('#afterInbox'); if (!el) return;
    const n = A ? A.photos.length : 0;
    const sugg = A ? A.photos.filter(p => p.suggested).length : 0;
    let html = `<div class="sec-title"><h2>📥 개선 후 사진함 <span class="chip">AI 자동 매칭</span></h2>${n ? `<span class="chip none">${n}장 대기</span>` : ''}</div>
      ${n ? '' : '<p class="hint m0">조치를 마친 뒤 찍은 사진을 한꺼번에 올리면, 조치가 끝나지 않은 부적합 항목의 <b>개선 전 사진과 비교해 어느 항목의 개선 후 사진인지 제안</b>합니다. 제안을 확인하고 <b>배정</b>해야 반영됩니다.</p>'}
      <div class="ext"><button class="btn sm" type="button" data-act="after-add" data-cam="1">📷 촬영</button><button class="btn sm primary" type="button" data-act="after-add">🖼 여러 장 한꺼번에 등록</button>${sugg ? `<button class="btn sm outline" type="button" data-act="after-apply-all">추천 매칭 모두 배정 (${sugg})</button>` : ''}</div>
      <div class="upl">${Uploads.html('after', 'action')}</div>`;
    if (n) {
      html += `<div class="match-list">${A.photos.map(p => {
        const sel = p.choice || p.suggested || (p.matches[0] && p.matches[0].item_id) || '';
        const cm = p.matches.find(m => m.item_id === sel) || p.matches[0];
        const it = A.items[sel];
        const opt = p.matches.map(m => { const x = A.items[m.item_id]; return `<option value="${m.item_id}" ${m.item_id === sel ? 'selected' : ''}>${m.score}% · ${esc(x.place)} · ${esc(x.name.slice(0, 30))}</option>`; }).join('');
        return `<div class="match" data-sid="${p.id}">
          <div class="pair"><figure><img class="zoom" src="${sThumb(p.id)}" data-full="${sFull(p.id)}" alt="개선 후 사진"><figcaption>개선 후 (새 사진)</figcaption></figure>
            <span class="arrow" aria-hidden="true">⇄</span>
            <figure>${it && it.before.length ? `<img class="zoom" src="${thumbUrl(it.before[0])}" data-full="${photoUrl(it.before[0])}" alt="개선 전 사진">` : '<div class="noimg">개선 전 사진 없음</div>'}<figcaption>개선 전 (기존)</figcaption></figure></div>
          <div class="grow">
            ${p.matches.length ? `<div class="chips">${cm.score >= A.min_score ? `<span class="chip ok">${sel === p.suggested ? '추천 · ' : ''}유사도 ${cm.score}%</span>` : `<span class="chip warn">유사도 낮음 (${cm.score}%) — 직접 확인</span>`}${p.taken_at ? `<span class="chip none">${esc(p.taken_at.replace('T', ' '))}</span>` : ''}</div>
              ${it ? `<p class="m0 mt8"><b>${esc(it.name)}</b></p><p class="hint m0">${esc(it.date)} · ${esc(it.place)}${it.report_no ? ' · ' + esc(it.report_no) : ''}${it.content ? ' — ' + esc(it.content) : ''}</p>` : ''}
              <div class="field mt8"><label class="f" for="mt-${p.id}">배정할 부적합 항목</label><select class="inp" id="mt-${p.id}" data-match="${p.id}">${opt}</select></div>`
            : `<p class="hint">비교할 부적합 항목이 없습니다. (조치가 끝나지 않았고 개선 전·현장 사진이 있는 항목이 대상입니다)</p>`}
            <div class="ext">${p.matches.length ? '<button class="btn sm primary" type="button" data-act="after-assign">배정</button>' : ''}<button class="btn sm" type="button" data-act="after-del">삭제</button></div>
          </div></div>`;
      }).join('')}</div>`;
    }
    el.innerHTML = html; applyWidths(el);
  }
  async function afterAdd(camera) {
    const files = await pickFiles(camera); if (!files.length) return;
    if ((A ? A.photos.length : 0) + files.length > 60) { toast('개선 후 사진함에는 최대 60장까지 둘 수 있습니다.', 'err'); return; }
    let n = 0;
    await Uploads.add(files, 'after', 'action', async () => { n++; }, '/api/after-inbox');
    await loadAfter();
    if (n && A) toast(`${n}장을 등록했습니다. 추천 매칭 ${A.photos.filter(p => p.suggested).length}건`, 'ok', 4000);
  }
  async function afterAssign(sid, itemId, quiet) {
    const r = await apiOk('POST', `/api/after-inbox/${sid}/assign`, { item_id: itemId });
    if (!r) return false;
    A = r.data; if (!quiet) { renderAfter(); toast('개선 후 사진으로 배정했습니다.', 'ok'); await load(); }
    return true;
  }
  async function afterApplyAll() {
    const list = A.photos.filter(p => p.suggested);
    const rows = list.map(p => `<li>${esc(A.items[p.suggested].name.slice(0, 40))} — 유사도 ${p.matches[0].score}%</li>`).join('');
    if (!(await confirmBox('추천 매칭 모두 배정', `유사도가 기준(${A.min_score}%) 이상인 ${list.length}장을 추천 항목의 <b>개선 후 사진</b>으로 배정합니다.<ul>${rows}</ul><p class="hint">사진이 맞는지 확인하셨나요? 잘못 배정한 사진은 아래 목록에서 삭제할 수 있습니다.</p>`, '모두 배정'))) return;
    let ok_ = 0;
    for (const p of list) { if (await afterAssign(p.id, p.suggested, true)) ok_++; }
    renderAfter(); await load();
    toast(`${ok_}장을 배정했습니다.`, 'ok');
  }

  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const act = b.dataset.act;
    if (act.startsWith('after-')) {
      const m = b.closest('[data-sid]'), sid = m && +m.dataset.sid;
      if (act === 'after-add') afterAdd(!!b.dataset.cam);
      if (act === 'after-apply-all') afterApplyAll();
      if (act === 'after-assign') { const v = +$(`[data-match="${sid}"]`).value; if (v) afterAssign(sid, v); }
      if (act === 'after-del' && (await confirmBox('사진 삭제', '개선 후 사진함에서 이 사진을 삭제하시겠습니까?', '삭제', true))) {
        const r = await apiOk('POST', '/api/after-inbox/delete', { ids: [sid] }); if (r) { A = r.data; renderAfter(); }
      }
      return;
    }
    const x = find(b);
    if (act === 'ng-status' && x) {
      const v = b.dataset.v; if (x.ng.status === v) return;
      if (v === 'done' && !x.after.length && !(await confirmBox('조치 완료 처리', '개선 후 사진이 등록되지 않았습니다. 그래도 조치 완료로 변경하시겠습니까?', '완료 처리'))) return;
      patch(x, { status: v }, `조치 상태를 '${ST[v]}'(으)로 변경했습니다.`);
    }
    if (act === 'ng-edit' && x) {
      const g = x.ng;
      const v = await modal({ title: '개선조치 내용 수정', html: `<div class="field"><label class="f" for="e-action">개선조치 내용</label><textarea class="inp" id="e-action" rows="3">${esc(g.action)}</textarea></div><div class="grid2"><div class="field"><label class="f" for="e-owner">조치 담당자</label><input class="inp" id="e-owner" value="${esc(g.owner)}"></div><div class="field"><label class="f" for="e-due">조치 예정일</label><input type="date" class="inp" id="e-due" value="${esc(g.due)}"></div></div><div class="err-msg hidden" id="e-err"></div><p class="hint">변경 내용은 이력으로 기록되며, 최초 보고서는 변경되지 않습니다.</p>`,
        buttons: [{ label: '취소', value: null }, { label: '저장', cls: 'primary', onClick: m => { const a = $('#e-action', m).value.trim(), o = $('#e-owner', m).value.trim(), d = $('#e-due', m).value; if (!a || !o || !d) { const er = $('#e-err', m); er.textContent = '모든 항목을 입력하세요.'; er.classList.remove('hidden'); return false; } return { action: a, owner: o, due: d }; } }] });
      if (v) patch(x, v, '개선조치 내용을 수정했습니다.');
    }
    if (act === 'ph-add' && x) {
      const files = await pickFiles(!!b.dataset.cam); if (!files.length) return;
      if (x.after.length + files.length > 10) { toast('개선 후 사진은 항목당 최대 10장까지 첨부할 수 있습니다.', 'err'); return; }
      await Uploads.add(files, x.item_id, 'action', async () => { toast('사진을 첨부했습니다.', 'ok'); await load(); });
    }
    if (act === 'ph-del') {
      if (!(await confirmBox('사진 삭제', '선택한 사진을 삭제하시겠습니까?', '삭제', true))) return;
      const r = await apiOk('DELETE', '/api/photos/' + b.dataset.photo, {});
      if (r) { toast('사진을 삭제했습니다.'); load(); }
    }
  });
  document.addEventListener('input', e => {
    const t = e.target; if (t.dataset.nf === undefined) return;
    F[t.dataset.nf] = t.type === 'checkbox' ? (t.checked ? '1' : '') : t.value;
    clearTimeout(timer); timer = setTimeout(load, t.dataset.nf === 'q' ? 350 : 0);
  });
  document.addEventListener('change', e => {
    const t = e.target; if (!t.dataset.match || !A) return;
    const p = A.photos.find(x => x.id === +t.dataset.match); if (!p) return;
    p.choice = +t.value; renderAfter();
  });
  load();
  loadAfter();
})();
