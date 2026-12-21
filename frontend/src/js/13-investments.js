        // ── Investimentos ─────────────────────────────────────────────────────
        window._inv = window._inv || { data: null, expanded: new Set(), redeemedOpen: new Set(), maturedOpen: new Set(), withdrawalsOpen: new Set() };

        const _INV_MONTHS = ['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'];
        const _invEsc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
        // Ocultar valores (olho no tile Aplicado): mascara todo valor em R$ da aba; percentuais continuam visíveis
        const _INV_MASK = '••••••';
        const _invHidden = () => { try { return localStorage.getItem('investmentsValuesHidden') === 'true'; } catch { return false; } };
        const _invM = s => _invHidden() ? _INV_MASK : s;
        const _invMoney = v => _invM(`${v < 0 ? '-' : ''}R$ ${formatBRL(Math.abs(v))}`);
        window._invToggleHidden = function(ev) {
            ev?.stopPropagation();
            try { localStorage.setItem('investmentsValuesHidden', _invHidden() ? 'false' : 'true'); } catch {}
            _invRender();
        };
        const _invDate = iso => iso ? iso.split('-').reverse().join('/') : '';
        const _invMonth = ym => { const [y, m] = ym.split('-'); return `${_INV_MONTHS[+m - 1]}/${y.slice(2)}`; };
        const _invMonthTitle = ym => { const [y, m] = ym.split('-'); return `${_INV_MONTHS[+m - 1]}/${y}`; };
        const _invToday = () => { const n = new Date(); return `${n.getFullYear()}-${String(n.getMonth()+1).padStart(2,'0')}-${String(n.getDate()).padStart(2,'0')}`; };
        const _invTheme = () => {
            const dark = document.body.classList.contains('dark-mode');
            return {
                dark,
                txt: dark ? '#e8eaed' : '#202124',
                sub: dark ? '#9aa0a6' : '#5f6368',
                border: dark ? '#5f6368' : '#dadce0',
                soft: dark ? '#303134' : '#f8f9fa',
                inputBg: dark ? '#3c4043' : '#fff',
                green: dark ? '#81c995' : '#188038',
                red: dark ? '#f28b82' : '#d93025',
                blue: dark ? '#8ab4f8' : '#1a73e8',
            };
        };
        const _invIcon = (path, size = 28) => path
            ? `<img src="${_invEsc(path)}" style="width:${size}px;height:${size}px;object-fit:contain;flex-shrink:0;">`
            : `<span style="width:${size}px;height:${size}px;display:inline-flex;align-items:center;justify-content:center;border-radius:50%;background:#e8f0fe;color:#1a73e8;flex-shrink:0;">${ic('bank', Math.round(size*0.6))}</span>`;

        async function loadInvestments() {
            const el = document.getElementById('investmentsContent');
            try {
                window._inv.data = await api(`${API}/investments/summary`);
            } catch (e) {
                el.innerHTML = `<p class="text-center py-8" style="color:#d93025;">Erro ao carregar investimentos: ${_invEsc(e.message)}</p>`;
                return;
            }
            _invRender();
        }

        function _invRender() {
            const d = window._inv.data;
            const t = _invTheme();
            const el = document.getElementById('investmentsContent');
            const totalApplied = d.sections.reduce((s, x) => s + x.applied, 0);
            const totalNet = d.sections.reduce((s, x) => s + x.net_value, 0);
            const real = _invRealReturn(_invActiveMonths(d));
            const netRate = _invNetRate(_invActiveMonths(d));
            // Visão do tile Rend. líquido real (histórico / 12 meses / 6 meses), alternada pelo clique
            const netMode = _INV_NET_MODES[window._inv.netMode];
            // Tile do último mês com IPCA: rendimento líquido real em R$ e % do mês
            const lastM = d.months.find(m => m.month === d.available_month);
            const lastPct = lastM && lastM.avg_capital > 0.5
                ? ((1 + lastM.net_yield / lastM.avg_capital) / (1 + lastM.ipca / 100) - 1) * 100 : null;
            const netVs = netMode.months
                ? _invNetRate(_invActiveMonths(d).filter(m => d.ipca_last_month && m.month > _invMonthsBack(d.ipca_last_month, netMode.months)))
                : netRate;
            // Bolinhas verticais no canto direito: quantas visões o tile tem e qual está ativa (clique alterna)
            const dots = (n, active) => `<div style="position:absolute;right:8px;top:50%;transform:translateY(-50%);display:flex;flex-direction:column;gap:4px;">${
                Array.from({ length: n }, (_, i) => `<span style="width:5px;height:5px;border-radius:50%;background:${i === active ? t.blue : t.border};"></span>`).join('')}</div>`;
            const netFlow = _invNetFlow(d);
            // Toggle do tile: histórico (meses com aplicação) × atual (última Selic diária anualizada vs. IPCA 12 meses)
            const selicNow = window._inv.selicNow;
            const selicVs = selicNow
                ? (d.selic_last_annual != null && d.ipca_12m != null ? ((1 + d.selic_last_annual / 100) / (1 + d.ipca_12m / 100) - 1) * 100 : null)
                : (real ? real.real : null);

            const selicInfo = d.selic_last_date
                ? `Selic ${fmtPct(d.selic_last_annual)}% a.a. · ${_invDate(d.selic_last_date)}`
                : `<span style="color:${t.red};">${ic('warn', 14, 'margin-top:-2px')} Selic diária ainda não carregada — rendimentos aparecerão após a próxima ingestão.</span>`;

            // Atualização manual da Selic (admin), no mesmo formato do botão do IPCA na aba Inflação
            const selicBtn = typeof user !== 'undefined' && user?.is_admin ? `
                        <button id="selicIngestBtn" onclick="triggerSelicIngest()" title="Atualizar Selic"
                            style="display:flex;align-items:center;justify-content:center;background:#f1f3f4;border:none;border-radius:50%;width:32px;height:32px;font-size:16px;cursor:pointer;flex-shrink:0;">
                            <span id="selicIngestIcon" style="display:flex;">${ic('refresh', 18)}</span>
                        </button>` : '';
            const header = `
                <div class="mb-3 flex items-center gap-2" style="justify-content:space-between;">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                        ${selicBtn}
                        <p class="text-xs" style="color:${t.sub};">${selicInfo}</p>
                    </div>
                    <button onclick="showInvestmentModal()" style="background:#1a73e8;color:#fff;border:none;border-radius:16px;padding:7px 14px;font-size:13px;font-weight:500;cursor:pointer;flex-shrink:0;">+ Aplicação</button>
                </div>
                <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:16px;">
                    <div class="bg-white rounded-lg shadow p-3" style="position:relative;">
                        <button class="ic-btn" onclick="_invToggleHidden(event)" title="${_invHidden() ? 'Mostrar valores' : 'Ocultar valores'}"
                            style="position:absolute;top:8px;right:8px;background:none;border:none;cursor:pointer;padding:2px;color:${t.sub};opacity:0.8;">${ic(_invHidden() ? 'viewOff' : 'view', 16)}</button>
                        <p class="text-xs" style="color:${t.sub};padding-right:22px;">${ic('money', 14, 'margin-top:-2px')} Aplicado</p>
                        <p class="font-bold mt-1" style="font-size:0.95rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${_invM(formatBRL(totalApplied))}</p>
                    </div>
                    <div class="bg-white rounded-lg shadow p-3">
                        <p class="text-xs" style="color:${t.sub};">${ic('growth', 14, 'margin-top:-2px')} Líquido</p>
                        <p class="font-bold mt-1" style="font-size:0.95rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:${t.blue} !important;">${_invM(formatBRL(totalNet))}${netRate != null ? ` <span style="font-size:0.75rem;font-weight:500;color:${t.txt} !important;">(${fmtPct(netRate.rate, 1)}% a.a.)</span>` : ''}</p>
                    </div>
                    <div class="bg-white rounded-lg shadow p-3" onclick="_invToggleSelicMode()" style="cursor:pointer;user-select:none;position:relative;padding-right:20px;">
                        ${dots(2, selicNow ? 1 : 0)}
                        <p class="text-xs" style="color:${t.sub};">${ic('percent', 14, 'margin-top:-2px')} Juro real a.a.</p>
                        <p class="font-bold mt-1" style="font-size:0.95rem;white-space:nowrap;${selicVs != null ? `color:${selicVs >= 0 ? t.green : t.red} !important;` : ''}">${selicVs != null ? `${fmtPct(selicVs, 1)}%` : '—'} <span style="font-size:0.7rem;font-weight:500;color:${t.sub} !important;">${selicNow ? 'atual' : 'histórico'}</span></p>
                    </div>
                    <div class="bg-white rounded-lg shadow p-3" onclick="_invCycleNetMode()" style="cursor:pointer;user-select:none;position:relative;padding-right:20px;">
                        ${dots(_INV_NET_MODES.length, window._inv.netMode)}
                        <p class="text-xs" style="color:${t.sub};">${ic('target', 14, 'margin-top:-2px')} Rend. líquido real a.a.</p>
                        <p class="font-bold mt-1" style="font-size:0.95rem;white-space:nowrap;${netVs ? `color:${netVs.real >= 0 ? t.green : t.red} !important;` : ''}">${netVs ? `${fmtPct(netVs.real, 1)}%` : '—'} <span style="font-size:0.7rem;font-weight:500;color:${t.sub} !important;">${netMode.label}</span></p>
                    </div>
                    <div class="bg-white rounded-lg shadow p-3">
                        <p class="text-xs" style="color:${t.sub};">${ic('balance', 14, 'margin-top:-2px')} Ganho líquido real</p>
                        <p class="font-bold mt-1" style="font-size:0.95rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;${netFlow ? `color:${netFlow.amount >= 0 ? t.green : t.red} !important;` : ''}">${netFlow ? _invM(Math.round(netFlow.amount).toLocaleString('pt-BR')) : '—'}${netFlow && netFlow.rate != null ? ` <span style="font-size:0.75rem;font-weight:500;color:${t.txt} !important;">(${fmtPct(netFlow.rate, 1)}% a.a.)</span>` : ''}</p>
                    </div>
                    <div class="bg-white rounded-lg shadow p-3">
                        <p class="text-xs" style="color:${t.sub};">${ic('calendar', 14, 'margin-top:-2px')} ${d.available_month ? _invMonthTitle(d.available_month) : 'Último mês'}</p>
                        <p class="font-bold mt-1" style="font-size:0.95rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:${d.available >= 0 ? t.green : t.red} !important;">${_invM(formatBRL(d.available))}${lastPct != null ? ` <span style="font-size:0.75rem;font-weight:500;color:${t.txt} !important;">(${fmtPct(lastPct, 2)}%)</span>` : ''}</p>
                    </div>
                </div>`;

            if (!d.sections.length) {
                el.innerHTML = header + `<p class="text-gray-500 text-center py-8">Nenhuma aplicação cadastrada</p>`;
                return;
            }

            const sections = d.sections.map((sec, si) => `
                <div class="mb-4">
                    <div style="display:flex;justify-content:space-between;align-items:baseline;margin:0 4px 8px;">
                        <h3 class="font-bold" style="font-size:1rem;">${_invEsc(sec.investment_type)}</h3>
                        <span class="text-xs" style="color:${t.sub};">líquido ${_invMoney(sec.net_value)}</span>
                    </div>
                    ${sec.institutions.map((inst, ii) => _invInstitutionCard(inst, si, ii, t)).join('')}
                </div>`).join('');

            el.innerHTML = header + sections + _invMonthlyTable(d, t);
        }

        function _invInstitutionCard(inst, si, ii, t) {
            const key = `${si}:${inst.institution}`;
            const open = window._inv.expanded.has(key);
            const month = window._inv.data.available_month;
            const line = (left, right) => `
                <div style="display:flex;justify-content:space-between;gap:8px;margin-top:2px;">
                    <span style="font-size:11px;color:${t.sub};white-space:nowrap;">${left}</span>
                    <span style="font-size:11px;color:${t.sub};white-space:nowrap;">${right}</span>
                </div>`;
            const signed = (v, txt) => `<span style="color:${v >= 0 ? t.green : t.red} !important;">${txt}</span>`;
            const head = `
                <div onclick="_invToggle('${si}', ${ii})" style="cursor:pointer;">
                    <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px;">
                        ${_invIcon(inst.institution_icon, 32)}
                        <p class="font-bold" style="flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${_invEsc(inst.institution)}</p>
                        <p class="font-bold" style="color:${t.blue} !important;white-space:nowrap;">${_invMoney(inst.net_value)}</p>
                        <span style="color:${t.sub};font-size:12px;transition:transform .2s;transform:rotate(${open ? 90 : 0}deg);">${ic('chevR', 14)}</span>
                    </div>
                    ${line(`Aplicado ${_invMoney(inst.applied)}`,
                           `${month ? _invMonthTitle(month) : 'Último mês'} ${signed(inst.available, _invMoney(inst.available))}`)}
                    ${line(`Rend. líquido ${_invMoney(inst.net_value - inst.applied)}`,
                           `Ganho líq. real ${signed(inst.var_net, _invM(`${inst.var_net < 0 ? '-' : ''}R$ ${Math.round(Math.abs(inst.var_net)).toLocaleString('pt-BR')}`))}`)}
                </div>`;
            return `<div class="bg-white rounded-lg shadow p-4 mb-3">${head}${open ? _invInstitutionDetail(inst, si, ii, t) : ''}</div>`;
        }

        function _invInstitutionDetail(inst, si, ii, t) {
            // accent1: o cinza das linhas do card da instituição, usado nos rótulos; os valores ficam na cor do texto
            const ac = v => `<span style="color:${t.sub} !important;">${v}</span>`;
            const row = a => {
                const amountColor = a.matured_date ? t.txt : a.closed_date ? t.red : t.green;
                const status = a.matured_date ? `${ac('Venceu em')} ${_invDate(a.matured_date)}`
                    : a.closed_date ? `${ac('Totalmente resgatada em')} ${_invDate(a.closed_date)}`
                    : [a.redeemed_pct > 0.01 ? `${fmtPct(a.redeemed_pct, 1)}% ${ac('resgatado')}` : '',
                       a.maturity_date ? `${ac('vence em')} ${_invDate(a.maturity_date)}` : ''].filter(Boolean).join(` ${ac('·')} `);
                const right = a.matured_date ? `
                        <p class="text-sm font-bold" style="color:${t.blue} !important;">${_invMoney(a.matured_net)}</p>
                        <p class="text-xs" style="color:${t.txt};">${ac('bruto')} ${_invMoney(a.matured_gross)}</p>
                        <p class="text-xs" style="color:${t.txt};">${ac('IR')} ${_invMoney(a.matured_ir)}${a.matured_iof > 0.005 ? ` ${ac('· IOF')} ${_invMoney(a.matured_iof)}` : ''}</p>`
                    : a.closed_date ? '' : `
                        <p class="text-sm font-bold" style="color:${t.blue} !important;">${_invMoney(a.net_value)}</p>
                        <p class="text-xs" style="color:${t.txt};">${ac('bruto')} ${_invMoney(a.gross_value)}</p>
                        <p class="text-xs" style="color:${t.txt};">${ac('IR')} ${_invMoney(a.ir)}${a.iof > 0.005 ? ` ${ac('· IOF')} ${_invMoney(a.iof)}` : ''}</p>`;
                return `
                <div style="display:flex;justify-content:space-between;gap:8px;padding:10px 0;border-top:1px solid ${t.border};">
                    <div style="min-width:0;">
                        <p class="text-sm font-medium">${_invDate(a.application_date)} · <span style="color:${amountColor} !important;">${_invMoney(a.amount)}</span></p>
                        <p class="text-xs" style="color:${t.txt};">${fmtPct(a.cdi_pct, a.cdi_pct % 1 ? 2 : 0)}% ${ac('do CDI ·')} ${a.days} ${ac(`dia${a.days === 1 ? '' : 's'} · IR`)} ${fmtPct(a.ir_rate, 1)}%</p>
                        ${status ? `<p class="text-xs" style="color:${t.txt};">${status}</p>` : ''}
                        ${a.notes ? `<p class="text-xs" style="color:${t.sub};">${_invEsc(a.notes)}</p>` : ''}
                    </div>
                    <div style="text-align:right;flex-shrink:0;">
                        ${right}
                        <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:2px;">
                            <button onclick="showInvestmentModal(${a.id})" class="ic-btn text-blue-600 text-sm">${ic('edit', 16)}</button>
                            <button onclick="deleteInvestment(${a.id})" class="ic-btn text-red-600 text-sm">${ic('trash', 16)}</button>
                        </div>
                    </div>
                </div>`;
            };
            const key = `${si}:${inst.institution}`;
            const group = (list, label, set, toggle) => !list.length ? '' : `
                <div onclick="${toggle}(${si}, ${ii})" style="display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid ${t.border};cursor:pointer;">
                    <span class="text-xs font-medium" style="color:${t.sub};">${label} (${list.length})</span>
                    <span style="color:${t.sub};font-size:12px;transition:transform .2s;transform:rotate(${set.has(key) ? 90 : 0}deg);">${ic('chevR', 14)}</span>
                </div>
                ${set.has(key) ? list.map(row).join('') : ''}`;
            const matured = inst.applications.filter(a => a.matured_date);
            const done = inst.applications.filter(a => a.closed_date && !a.matured_date);
            const apps = inst.applications.filter(a => !a.closed_date && !a.matured_date).map(row).join('')
                + group(matured, 'Vencidas', window._inv.maturedOpen, '_invToggleMatured')
                + group(done, 'Totalmente resgatadas', window._inv.redeemedOpen, '_invToggleRedeemed');

            const wdsOpen = window._inv.withdrawalsOpen.has(`${si}:${inst.institution}`);
            const wds = inst.withdrawals.length ? `
                <div onclick="_invToggleWithdrawals(${si}, ${ii})" style="display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid ${t.border};cursor:pointer;">
                    <span class="text-xs font-medium" style="color:${t.sub};">Resgates (${inst.withdrawals.length})</span>
                    <span style="color:${t.sub};font-size:12px;transition:transform .2s;transform:rotate(${wdsOpen ? 90 : 0}deg);">${ic('chevR', 14)}</span>
                </div>
                ${!wdsOpen ? '' : inst.withdrawals.map(w => `
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-top:1px solid ${t.border};">
                        <div>
                            <p class="text-sm">${_invDate(w.withdrawal_date)} · <span style="color:${t.red} !important;">${_invMoney(w.amount)}</span></p>
                            <p class="text-xs" style="color:${t.txt};">${ac('bruto')} ${_invMoney(w.gross)} ${ac('· IR')} ${_invMoney(w.ir)}${w.iof > 0.005 ? ` ${ac('· IOF')} ${_invMoney(w.iof)}` : ''}</p>
                        </div>
                        <div style="display:flex;gap:10px;flex-shrink:0;">
                            <button onclick="showInvestmentWithdrawalModal(${si}, ${ii}, ${w.id})" class="ic-btn text-blue-600 text-sm">${ic('edit', 16)}</button>
                            <button onclick="deleteInvestmentWithdrawal(${w.id})" class="ic-btn text-red-600 text-sm">${ic('trash', 16)}</button>
                        </div>
                    </div>`).join('')}` : '';

            return `
                <div style="margin-top:12px;">
                    ${apps}
                    ${wds}
                    <div style="margin-top:12px;">
                        <button onclick="showInvestmentWithdrawalModal(${si}, ${ii})" style="background:transparent;color:${t.blue};border:1px solid ${t.border};border-radius:16px;padding:5px 12px;font-size:12px;font-weight:500;cursor:pointer;">Registrar resgate</button>
                    </div>
                </div>`;
        }

        window._invToggle = function(si, ii) {
            const inst = window._inv.data.sections[si].institutions[ii];
            const key = `${si}:${inst.institution}`;
            window._inv.expanded.has(key) ? window._inv.expanded.delete(key) : window._inv.expanded.add(key);
            _invRender();
        };

        window._invToggleWithdrawals = function(si, ii) {
            const key = `${si}:${window._inv.data.sections[si].institutions[ii].institution}`;
            window._inv.withdrawalsOpen.has(key) ? window._inv.withdrawalsOpen.delete(key) : window._inv.withdrawalsOpen.add(key);
            _invRender();
        };

        window.triggerSelicIngest = async function() {
            const btn = document.getElementById('selicIngestBtn');
            const icon = document.getElementById('selicIngestIcon');
            if (!btn) return;
            btn.disabled = true;
            icon.style.animation = 'spin 1s linear infinite';
            let ok = false;
            try {
                await api(`${API}/admin/selic/ingest`, { method: 'POST' });
                ok = true;
                await loadInvestments();
            } catch (e) {
                alert('Erro ao atualizar Selic: ' + e.message);
            } finally {
                // a tela pode ter sido redesenhada: pega o botão atual
                const b = document.getElementById('selicIngestBtn'), i = document.getElementById('selicIngestIcon');
                if (b) b.disabled = false;
                if (i) {
                    i.style.animation = '';
                    i.innerHTML = ic(ok ? 'ok' : 'err', 18);
                    setTimeout(() => { const j = document.getElementById('selicIngestIcon'); if (j) j.innerHTML = ic('refresh', 18); }, 3000);
                }
            }
        };

        window._invToggleMatured = function(si, ii) {
            const key = `${si}:${window._inv.data.sections[si].institutions[ii].institution}`;
            window._inv.maturedOpen.has(key) ? window._inv.maturedOpen.delete(key) : window._inv.maturedOpen.add(key);
            _invRender();
        };

        window._invToggleRedeemed = function(si, ii) {
            const key = `${si}:${window._inv.data.sections[si].institutions[ii].institution}`;
            window._inv.redeemedOpen.has(key) ? window._inv.redeemedOpen.delete(key) : window._inv.redeemedOpen.add(key);
            _invRender();
        };

        // Meses com dinheiro aplicado (sem aplicação não há rendimento nem correção a mostrar).
        const _invActiveMonths = d => d.months.filter(m =>
            Math.abs(m.net_yield) >= 0.005 || m.contributions > 0 || m.gross_value >= 1);

        // Selic e IPCA compostos no período, anualizados (base 12 meses), e o ganho real entre eles.
        // Rendimento líquido anualizado: taxa de cada mês = rendimento líquido ÷ capital médio do mês, composta.
        function _invNetRate(months) {
            const ms = months.filter(m => m.avg_capital > 0.5);
            if (!ms.length) return null;
            const f = ms.reduce((x, m) => x * (1 + m.net_yield / m.avg_capital), 1);
            const fi = ms.reduce((x, m) => x * (1 + m.ipca / 100), 1);
            const ann = x => (Math.pow(x, 12 / ms.length) - 1) * 100;
            return { rate: ann(f), real: ann(f / fi) };  // real: (1 + líquido) ÷ (1 + IPCA) − 1
        }

        // Ganho líquido real: rendimento acima do IPCA − resgates (0 = sacou exatamente o rendimento real; positivo =
        // a reserva cresce; negativo = consumiu capital), em % dos aportes, dividido pelos anos em que havia
        // dinheiro aplicado (dias cobertos por ao menos uma aplicação, da aplicação ao resgate que a esgotou,
        // até o último dia do último mês com IPCA; ÷ 365). Aportes depois do corte ficam de fora; resgates entram todos.
        // Dias (corridos) em que ao menos uma aplicação existia, até `cut` — períodos sem aplicação ficam de fora.
        function _invActiveDays(apps, cut) {
            const day = s => Date.UTC(...s.split('-').map((v, i) => i === 1 ? v - 1 : +v)) / 864e5;
            const spans = apps.map(a => { const end = a.matured_date || a.closed_date; return [day(a.application_date), day(end && end < cut ? end : cut)]; })
                .sort((x, y) => x[0] - y[0]);
            let total = 0, s0 = null, e0 = null;
            for (const [s, e] of spans) {
                if (e0 === null || s > e0) { if (e0 !== null) total += e0 - s0; s0 = s; e0 = e; }
                else e0 = Math.max(e0, e);
            }
            return e0 === null ? 0 : total + (e0 - s0);
        }

        function _invNetFlow(d) {
            if (!d.ipca_last_month) return null;
            const [cy, cm] = d.ipca_last_month.split('-').map(Number);
            const cut = `${d.ipca_last_month}-${String(new Date(cy, cm, 0).getDate()).padStart(2, '0')}`;
            const insts = d.sections.flatMap(s => s.institutions);
            const apps = insts.flatMap(i => i.applications).filter(a => a.application_date <= cut);
            if (!apps.length) return null;
            const contributions = apps.reduce((s, a) => s + a.amount, 0);
            // todos os resgates, inclusive depois do último IPCA: já saem da reserva acumulada
            const withdrawals = insts.flatMap(i => i.withdrawals).reduce((s, w) => s + w.amount, 0);
            const above = d.months.reduce((s, m) => s + m.above_inflation, 0);
            const years = _invActiveDays(apps, cut) / 365;
            const amount = above - withdrawals;
            return { amount, rate: years > 0 ? amount / contributions / years * 100 : null };
        }

        function _invRealReturn(months) {
            const ms = months.filter(m => m.selic != null);
            if (!ms.length) return null;
            const fs = ms.reduce((f, m) => f * (1 + m.selic / 100), 1);
            const fi = ms.reduce((f, m) => f * (1 + m.ipca / 100), 1);
            const ann = f => (Math.pow(f, 12 / ms.length) - 1) * 100;
            return { months: ms.length, selic: ann(fs), ipca: ann(fi), real: (Math.pow(fs / fi, 12 / ms.length) - 1) * 100 };
        }

        // 'YYYY-MM' n meses antes
        const _invMonthsBack = (ym, n) => { const [y, m] = ym.split('-').map(Number); const t = y * 12 + (m - 1) - n; return `${Math.floor(t / 12)}-${String(t % 12 + 1).padStart(2, '0')}`; };
        // Visões do tile Rend. líquido real: histórico (todos os meses com aplicação) e últimos N meses com IPCA
        const _INV_NET_MODES = [{ label: 'histórico', months: 0 }, { label: '12 meses', months: 12 }, { label: '6 meses', months: 6 }];
        window._inv.netMode = (() => {
            try {
                const v = localStorage.getItem('inv_net_mode');
                if (v != null) return Math.min(Math.max(parseInt(v, 10) || 0, 0), _INV_NET_MODES.length - 1);
                return localStorage.getItem('inv_net_12m') === '1' ? 1 : 0;  // preferência antiga (histórico/12m)
            } catch (e) { return 0; }
        })();
        window._invCycleNetMode = function() {
            window._inv.netMode = (window._inv.netMode + 1) % _INV_NET_MODES.length;
            try { localStorage.setItem('inv_net_mode', String(window._inv.netMode)); } catch (e) {}
            _invRender();
        };
        window._inv.selicNow = (() => { try { return localStorage.getItem('inv_selic_now') === '1'; } catch (e) { return false; } })();
        window._invToggleSelicMode = function() {
            window._inv.selicNow = !window._inv.selicNow;
            try { localStorage.setItem('inv_selic_now', window._inv.selicNow ? '1' : '0'); } catch (e) {}
            _invRender();
        };

        window._invToggleYear = function(y) {
            const open = window._inv.yearsOpen;
            open.has(y) ? open.delete(y) : open.add(y);
            _invRender();
        };

        function _invMonthlyTable(d, t) {
            const months = _invActiveMonths(d);
            if (!months.length) return '';
            const years = [...new Set(months.map(m => m.month.slice(0, 4)))].sort().reverse();
            window._inv.yearsOpen ||= new Set([years[0]]);
            // Compacta para caber no celular sem rolagem lateral: sem "R$" nas células, fonte 11px, padding menor
            const cell = 'padding:8px 3px;text-align:right;white-space:nowrap;';
            const num = v => _invM((Math.abs(v) < 0.005 ? 0 : v).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
            const pct = v => v != null ? `${fmtPct(v)}%` : '—';
            const money = (v, bold) => `<td style="${cell}${bold ? 'font-weight:600;' : ''}color:${v >= 0 ? t.green : t.red};">${num(v)}</td>`;
            // Rendimento líquido real do mês: (1 + líquido ÷ capital médio) ÷ (1 + IPCA) − 1
            const realF = m => m.ipca == null || !(m.avg_capital > 0.5) ? null : (1 + m.net_yield / m.avg_capital) / (1 + m.ipca / 100);
            const realPct = (v, bold) => v == null ? `<td style="${cell}">—</td>`
                : `<td style="${cell}${bold ? 'font-weight:600;' : ''}color:${v >= 0 ? t.green : t.red};">${fmtPct(v)}%</td>`;
            const body = years.map(y => {
                const ms = months.filter(m => m.month.startsWith(y)).reverse();
                const open = window._inv.yearsOpen.has(y);
                const sum = f => ms.reduce((s, m) => s + m[f], 0);
                const acc = f => ms.some(m => m[f] == null) ? null : (ms.reduce((x, m) => x * (1 + m[f] / 100), 1) - 1) * 100;
                const head = `
                    <tr onclick="_invToggleYear('${y}')" style="border-top:1px solid ${t.border};cursor:pointer;background:${t.soft};">
                        <td style="padding:8px 3px;white-space:nowrap;font-weight:700;">
                            <span style="display:inline-block;font-size:10px;color:${t.sub};transition:transform .2s;transform:rotate(${open ? 90 : 0}deg);">${ic('chevR', 14)}</span> ${y}
                        </td>
                        <td style="${cell}font-weight:600;">${num(sum('net_yield'))}</td>
                        <td style="${cell}font-weight:600;">${pct(acc('selic'))}</td>
                        <td style="${cell}font-weight:600;">${pct(acc('ipca'))}</td>
                        ${money(sum('above_inflation'), true)}
                        ${realPct(ms.some(m => realF(m) == null) ? null : (ms.reduce((x, m) => x * realF(m), 1) - 1) * 100, true)}
                    </tr>`;
                const rows = !open ? '' : ms.map(m => `
                    <tr style="border-top:1px solid ${t.border};">
                        <td style="padding:8px 3px 8px 16px;white-space:nowrap;">${_invMonth(m.month)}</td>
                        <td style="${cell}">${num(m.net_yield)}</td>
                        <td style="${cell}">${pct(m.selic)}</td>
                        <td style="${cell}">${pct(m.ipca)}</td>
                        ${money(m.above_inflation, false)}
                        ${realPct(realF(m) == null ? null : (realF(m) - 1) * 100, false)}
                    </tr>`).join('');
                return head + rows;
            }).join('');
            return `
                <div class="bg-white rounded-lg shadow p-4 mb-4">
                    <h3 class="font-bold mb-2" style="font-size:1rem;">Rendimento mensal</h3>
                    <div style="overflow-x:auto;">
                    <table style="width:100%;font-size:11px;border-collapse:collapse;">
                        <thead><tr style="color:${t.sub};font-size:11px;">
                            <th style="text-align:left;padding:4px 3px;font-weight:500;">Mês</th>
                            <th style="text-align:right;padding:4px 3px;font-weight:500;">Rend. líquido</th>
                            <th style="text-align:right;padding:4px 3px;font-weight:500;">Selic</th>
                            <th style="text-align:right;padding:4px 3px;font-weight:500;">IPCA</th>
                            <th style="text-align:right;padding:4px 3px;font-weight:500;">Rend. líq. real</th>
                            <th style="text-align:right;padding:4px 3px;font-weight:500;">(%)</th>
                        </tr></thead>
                        <tbody>${body}</tbody>
                    </table>
                    </div>
                </div>`;
        }

        function _invFindApp(id) {
            for (const sec of window._inv.data?.sections || [])
                for (const inst of sec.institutions) {
                    const a = inst.applications.find(x => x.id === id);
                    if (a) return { ...a, investment_type: sec.investment_type, institution: inst.institution };
                }
            return null;
        }

        window.showInvestmentModal = function(id = null) {
            const t = _invTheme();
            const a = id ? _invFindApp(id) : null;
            const d = window._inv.data || { types: ['CDB'], sections: [] };
            const insts = d.sections.flatMap(s => s.institutions);
            const inputStyle = `width:100%;padding:10px 14px;border:1px solid ${t.border};border-radius:10px;font-size:0.95rem;background:${t.inputBg};color:${t.txt};box-sizing:border-box;`;
            const label = txt => `<label style="font-size:0.82rem;color:${t.sub};display:block;margin-bottom:5px;">${txt}</label>`;
            const icon = a?.institution_icon || '';

            openFormModal({ icon: 'reserves', title: a ? 'Editar aplicação' : 'Nova aplicação', onsubmit: `saveInvestment(event, ${id || 'null'})`, body: `
                    <div>
                        ${label('Tipo de investimento')}
                        <select id="inv_type" style="${inputStyle}">
                            ${d.types.map(x => `<option value="${x}" ${(a?.investment_type || 'CDB') === x ? 'selected' : ''}>${x}</option>`).join('')}
                        </select>
                    </div>
                    <div>
                        ${label('Instituição')}
                        <div style="display:flex;gap:8px;align-items:center;">
                            <button type="button" onclick="_invToggleGallery()" id="inv_icon_preview" title="Escolher ícone"
                                style="width:46px;height:42px;border:1px solid ${t.border};border-radius:10px;background:${t.inputBg};display:flex;align-items:center;justify-content:center;cursor:pointer;flex-shrink:0;">${_invIcon(icon, 28)}</button>
                            <input type="text" id="inv_institution" list="inv_institutions" value="${_invEsc(a?.institution || '')}" placeholder="Ex: Nubank, Inter..." required
                                oninput="_invInstitutionTyped(this.value)" style="${inputStyle}">
                            <datalist id="inv_institutions">${insts.map(i => `<option value="${_invEsc(i.institution)}">`).join('')}</datalist>
                        </div>
                        <input type="hidden" id="inv_icon" value="${_invEsc(icon)}">
                        <div id="inv_gallery" class="hidden" style="margin-top:10px;border:1px solid ${t.border};border-radius:12px;background:${t.inputBg};padding:10px;max-height:260px;overflow-y:auto;">
                            <div id="inv_gallery_grid" style="display:grid;grid-template-columns:repeat(5,1fr);gap:8px;">
                                <span style="font-size:12px;color:${t.sub};">Carregando...</span>
                            </div>
                        </div>
                    </div>
                    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
                        <div>
                            ${label('% do CDI')}
                            <input type="number" id="inv_cdi" value="${a?.cdi_pct ?? 100}" step="0.01" min="0.01" required style="${inputStyle}">
                        </div>
                        <div>
                            ${label('Valor aplicado (R$)')}
                            <input type="number" id="inv_amount" value="${a?.amount ?? ''}" step="0.01" min="0.01" placeholder="0,00" required style="${inputStyle}">
                        </div>
                    </div>
                    <div>
                        ${label('Data da aplicação')}
                        <input type="date" id="inv_date" value="${a?.application_date || _invToday()}" max="${_invToday()}" required style="${inputStyle}">
                    </div>
                    <div>
                        ${label('Vencimento (opcional)')}
                        <input type="date" id="inv_maturity" value="${a?.maturity_date || ''}" style="${inputStyle}">
                        <p style="font-size:11px;color:${t.sub};margin-top:5px;">No vencimento o banco paga tudo automaticamente. Não conta como resgate.</p>
                    </div>
                    <div>
                        ${label('Notas (opcional)')}
                        <textarea id="inv_notes" rows="2" placeholder="Ex: liquidez, observações..." style="${inputStyle};resize:vertical;">${_invEsc(a?.notes || '')}</textarea>
                    </div>
                    <div id="inv_error" class="hidden" style="color:#d93025;font-size:0.85rem;"></div>` });
        };

        window._invSetIcon = function(path) {
            document.getElementById('inv_icon').value = path || '';
            document.getElementById('inv_icon_preview').innerHTML = _invIcon(path, 28);
            document.querySelectorAll('#inv_gallery_grid [data-path]').forEach(el => {
                el.style.borderColor = el.dataset.path === path ? '#1a73e8' : 'transparent';
            });
        };

        window._invInstitutionTyped = function(name) {
            const match = (window._inv.data?.sections || []).flatMap(s => s.institutions)
                .find(i => i.institution.toLowerCase() === name.trim().toLowerCase());
            if (match?.institution_icon) _invSetIcon(match.institution_icon);
        };

        window._invToggleGallery = async function() {
            const gallery = document.getElementById('inv_gallery');
            gallery.classList.toggle('hidden');
            if (gallery.classList.contains('hidden') || gallery.dataset.loaded) return;
            const t = _invTheme();
            try {
                const { icons } = await api(`${API}/payment-methods/icons-library`);
                const current = document.getElementById('inv_icon').value;
                const sorted = [...icons].sort((a, b) => a.split('/').pop().toLowerCase().localeCompare(b.split('/').pop().toLowerCase()));
                document.getElementById('inv_gallery_grid').innerHTML = sorted.map(path => `
                    <div data-path="${_invEsc(path)}" onclick="_invSetIcon(this.dataset.path)"
                        style="height:48px;border-radius:10px;border:2px solid ${path === current ? '#1a73e8' : 'transparent'};background:${t.soft};display:flex;align-items:center;justify-content:center;cursor:pointer;">
                        <img src="${_invEsc(path)}" style="width:30px;height:30px;object-fit:contain;pointer-events:none;">
                    </div>`).join('');
                gallery.dataset.loaded = '1';
            } catch (e) {
                document.getElementById('inv_gallery_grid').innerHTML = `<span style="font-size:12px;color:#d93025;">Erro ao carregar ícones</span>`;
            }
        };

        window.saveInvestment = async function(event, id) {
            event.preventDefault();
            const errEl = document.getElementById('inv_error');
            const body = {
                investment_type: document.getElementById('inv_type').value,
                institution: document.getElementById('inv_institution').value.trim(),
                institution_icon: document.getElementById('inv_icon').value || null,
                cdi_pct: parseFloat(document.getElementById('inv_cdi').value),
                amount: parseFloat(document.getElementById('inv_amount').value),
                application_date: document.getElementById('inv_date').value,
                maturity_date: document.getElementById('inv_maturity').value || null,
                notes: document.getElementById('inv_notes').value.trim() || null,
            };
            try {
                await api(`${API}/investments${id ? `/${id}` : ''}`, { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) });
                closeModal();
                loadInvestments();
            } catch (e) {
                errEl.textContent = e.message || 'Erro ao salvar';
                errEl.classList.remove('hidden');
            }
        };

        window.deleteInvestment = async function(id) {
            if (!confirm('Excluir esta aplicação?')) return;
            try {
                await api(`${API}/investments/${id}`, { method: 'DELETE' });
                loadInvestments();
            } catch (e) { alert(e.message); }
        };

        window.showInvestmentWithdrawalModal = function(si, ii, wid = null) {
            const t = _invTheme();
            const sec = window._inv.data.sections[si];
            const inst = sec.institutions[ii];
            const w = wid ? inst.withdrawals.find(x => x.id === wid) : null;
            window._inv.withdrawTarget = { investment_type: sec.investment_type, institution: inst.institution };
            window._inv.withdrawEditId = w ? w.id : null;
            const inputStyle = `width:100%;padding:10px 14px;border:1px solid ${t.border};border-radius:10px;font-size:0.95rem;background:${t.inputBg};color:${t.txt};box-sizing:border-box;`;
            const label = txt => `<label style="font-size:0.82rem;color:${t.sub};display:block;margin-bottom:5px;">${txt}</label>`;
            const suggested = inst.available > 0.005 ? inst.available.toFixed(2) : '';

            openFormModal({ icon: 'atm', title: w ? 'Editar resgate' : 'Registrar resgate', onsubmit: 'saveInvestmentWithdrawal(event)', body: `
                    <div style="display:flex;align-items:center;gap:10px;">
                        ${_invIcon(inst.institution_icon, 30)}
                        <div>
                            <p class="font-bold">${_invEsc(inst.institution)}</p>
                            <p class="text-xs" style="color:${t.sub};">${_invEsc(sec.investment_type)} · saldo líquido ${_invMoney(inst.net_value)}</p>
                        </div>
                    </div>
                    <div>
                        ${label('Valor do resgate (R$)')}
                        <input type="number" id="invw_amount" value="${w ? w.amount : suggested}" step="0.01" min="0.01" required style="${inputStyle}">
                        <p style="font-size:11px;color:${t.sub};margin-top:5px;">O valor que caiu na conta (o "líquido" do comprovante). O app calcula o IR e de quais aplicações o resgate sai, na mesma ordem do banco.</p>
                    </div>
                    <div>
                        ${label('Data do resgate')}
                        <input type="date" id="invw_date" value="${w?.withdrawal_date || _invToday()}" max="${_invToday()}" required style="${inputStyle}">
                    </div>
                    <div id="invw_error" class="hidden" style="color:#d93025;font-size:0.85rem;"></div>` });
        };

        window.saveInvestmentWithdrawal = async function(event) {
            event.preventDefault();
            const errEl = document.getElementById('invw_error');
            const body = {
                ...window._inv.withdrawTarget,
                amount: parseFloat(document.getElementById('invw_amount').value),
                withdrawal_date: document.getElementById('invw_date').value,
            };
            try {
                const id = window._inv.withdrawEditId;
                await api(`${API}/investments/withdrawals${id ? `/${id}` : ''}`, { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) });
                closeModal();
                loadInvestments();
            } catch (e) {
                errEl.textContent = e.message || 'Erro ao salvar';
                errEl.classList.remove('hidden');
            }
        };

        window.deleteInvestmentWithdrawal = async function(id) {
            if (!confirm('Excluir este resgate?')) return;
            try {
                await api(`${API}/investments/withdrawals/${id}`, { method: 'DELETE' });
                loadInvestments();
            } catch (e) { alert(e.message); }
        };
