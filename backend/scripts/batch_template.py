"""Excel formulas for the limit-batch model and memory-bandwidth calibration.

The workbook cannot call the Python solver, so the limit batch is found by
bisection on the same predicates the API uses. Analytic throughput is monotone
in the batch, which is the case the sheet can express (a measured throughput
is a single number, not a table).
"""

from __future__ import annotations

from copy import copy

from openpyxl.worksheet.datavalidation import DataValidation

from core.methodology_constants import ETA_MEM_DEFAULT

N_BISECT = 40

# Scalar block.
R_GPU = 5
R_ETA = 6
R_BW = 7
R_KKV = 8
R_BHI = 9
R_BMEM = 10
R_SSIM = 11
R_RHO = 12
R_THPF_C = 13
R_THPF_S = 14
R_THDEC = 15
R_SYNC = 16
R_TOOLS = 17
R_SCOPE = 18
R_LINK = 19

# Echoes of the search, so the sizing sheet does not point into the grid.
R_BLIM = 20
R_CONSTRAINT = 21
R_CLIM = 22
R_FLUX = 23
R_CAP = 24
R_COMP = 25
R_COLO = 26
R_BWORK = 27

R_STATE0 = 29
R_E2E0 = 31
R_TTFT0 = 32
R_Q0 = 33
R_INCON = 34
R_FREQ = 35
R_WQ = 36
R_LOW = 37
R_SLA0 = 38
R_SLA_ON = 39
R_STATUS = 40

R_PF_PROBE = 42
R_PF0 = 43
R_PF_LAST = R_PF0 + N_BISECT - 1  # 82
R_BPF = 84

R_Q_PROBE = 86
R_Q_SEARCH = 87
R_Q_LAST = R_Q_SEARCH + N_BISECT - 1
R_BQ = 128

R_SLA_PROBE = 130
R_SLA_SEARCH = 131
R_SLA_LAST = R_SLA_SEARCH + N_BISECT - 1
R_BSLA = 172

R_LIM_CALC = 174  # b_lim value, before the echo
R_LIM_NAME = 175
R_LIM_STATE = 177
R_CLIM_CALC = 179
R_FLUX_CALC = 180
R_CAP_CALC = 181
R_COMP_CALC = 182
R_COLO_CALC = 183
R_CAPPED = 184
R_LAM = 185

R_WORK_PROBE = 187
R_WORK0 = 188
R_WORK_LAST = R_WORK0 + N_BISECT - 1
R_BWORK_CALC = 229
R_WORK_STATE = 231


def _p_eff(n: str) -> str:
    return (
        f"IF(Inputs!$D$52,Inputs!$D$48+Inputs!$D$49*(1-POWER(1-Inputs!$D$50/MAX(Inputs!$D$51,1),{n})),"
        f"IF(OR(Inputs!$D$37<Inputs!$D$36,Inputs!$D$51>1),Inputs!$D$36,Inputs!$D$37))"
    )


def _sel(a: str, b: str) -> str:
    return f"IF(AND({a}<=0,{b}<=0),0,IF({b}<=0,{a},IF({a}<=0,{b},MIN({a},{b}))))"


def _link_formula() -> str:
    """Same classes as the service: a named link, otherwise a hint in the GPU name."""
    link = 'LOWER(Inputs!$D$95&"")'
    name = 'LOWER(Inputs!$D$25&"")'
    named = (
        f'IF(OR({link}="nvlink",{link}="nvlink_sxm"),"nvlink",'
        f'IF(OR({link}="pcie4",{link}="pcie5"),"pcie",'
        f'IF(OR({link}="infiniband",{link}="roce"),"internode","")))'
    )
    hinted = (
        f'IF(OR(ISNUMBER(SEARCH("sxm",{name})),ISNUMBER(SEARCH("nvl",{name})),'
        f'ISNUMBER(SEARCH("oam",{name})),ISNUMBER(SEARCH("nvlink",{name}))),"nvlink",'
        f'IF(ISNUMBER(SEARCH("pcie",{name})),"pcie","unknown"))'
    )
    return f'=IF({named}="",{hinted},{named})'


def _eta_formula() -> str:
    raw = "Sizing!$D$11"
    tp = f"MAX({raw},1)"
    exp = f"FLOOR(LOG({tp},2),1)"
    frac = f"(LOG({tp},2)-({exp}))"
    nv = (1, 0.9, 0.75, 0.6)
    pc = (1, 0.85, 0.65, 0.5)

    def pick(e: str, vals: tuple[float, float, float, float]) -> str:
        a, b, c, d = vals
        return f"IF({e}<=0,{a},IF({e}=1,{b},IF({e}=2,{c},{d})))"

    def interp(vals: tuple[float, float, float, float]) -> str:
        return f"({pick(exp, vals)}*(1-({frac}))+{pick(f'({exp}+1)', vals)}*({frac}))"

    table = f'IF($B${R_LINK}="pcie",{interp(pc)},{interp(nv)})'
    wide = f'IF($B${R_LINK}="pcie",0.5,0.6)'
    return (
        f"=IF({raw}<=1,1,"
        f"IF(AND(ISNUMBER(Inputs!$D$94),Inputs!$D$94>0),Inputs!$D$94,"
        f'IF($B${R_LINK}="unknown",1,'
        f"IF({raw}>=8,{wide},{table}))))"
    )


def _k_kv_formula() -> str:
    g = "Sizing!$D$11"
    return f"=IF({g}<=1,1,IF(Inputs!$D$47,{g},{g}/MIN({g},MAX(1,Inputs!$D$41))))"


def _th_dec_formula() -> str:
    denom = "Sizing!$D$25+4*Inputs!$D$38*Inputs!$D$91*(Inputs!$D$21+(Inputs!$D$22-1)/2)"
    return f"=IF(OR(Sizing!$D$26<=0,({denom})<=0),0,Sizing!$D$26*Inputs!$D$62/({denom}))"


def _den(weight: str, calls: str) -> str:
    return f"({weight}*10^9*Inputs!$D$54+{calls}*Sizing!$D$7*$B${R_KKV}*1024^3+Inputs!$D$72*1024^3)"


def _write_state(ws, row: int, ok: str | None) -> None:
    """Instance state at the batch in column D. ``ok`` is a predicate on that state."""
    b, n = f"D{row}", f"E{row}"
    p = f"F{row}"
    den_pf = _den(p, b)
    den_dec = _den(p, n)
    ws[f"E{row}"] = f"={b}+1"
    ws[f"F{row}"] = f"={_p_eff(n)}"
    ws[f"G{row}"] = (
        f'=IF(OR($B${R_BW}<=0,Inputs!$D$70<=0,Inputs!$D$69<>"continuous"),0,'
        f"IF({den_pf}<=0,0,Inputs!$D$70*$B${R_BW}*10^9*Inputs!$D$63/{den_pf}))"
    )
    ws[f"H{row}"] = (
        f'=IF(Inputs!$D$65>0,Inputs!$D$65,IF(Inputs!$D$69="continuous",'
        f"{_sel(f'$B${R_THPF_C}', f'G{row}')},$B${R_THPF_S}))"
    )
    ws[f"I{row}"] = f"=IF({n}>0,$B${R_THDEC}/{n},0)"
    ws[f"J{row}"] = f"=IF(OR($B${R_BW}<=0,{den_dec}<=0),0,$B${R_BW}*10^9*Inputs!$D$63/{den_dec})"
    ws[f"K{row}"] = f"=IF(Inputs!$D$66>0,Inputs!$D$66,{_sel(f'I{row}', f'J{row}')})*Inputs!$D$68"
    ws[f"L{row}"] = f"=IF(OR(H{row}<=0,K{row}<=0),1E99,Sizing!$D$27/H{row}+Inputs!$D$22/K{row})"
    ws[f"M{row}"] = f"=IF(OR({b}<=0,L{row}>=1E98,L{row}<=0),0,{b}/L{row})"
    ws[f"N{row}"] = (
        f"=IF({b}<=0,0,IF(OR(H{row}<=0,L{row}>=1E98),1E99,{b}*(Sizing!$D$27/H{row})/L{row}))"
    )
    ws[f"O{row}"] = (
        f"=IF(N{row}<=0,0,IF(OR(N{row}>=1,H{row}<=0),1E99,N{row}/(2*(1-N{row}))*Sizing!$D$27/H{row}))"
    )
    ws[f"P{row}"] = f"=IF(OR(L{row}>=1E98,O{row}>=1E98),1E99,L{row}+O{row}+Inputs!$D$71)"
    ws[f"Q{row}"] = (
        f"=IF(OR(H{row}<=0,K{row}<=0,O{row}>=1E98),1E99,"
        f"O{row}+Sizing!$D$27/H{row}+1/K{row}+Inputs!$D$71)"
    )
    ws[f"R{row}"] = (
        f"=IF($B${R_SCOPE}=1,IF(P{row}>=1E98,1E99,P{row}*Inputs!$D$81+$B${R_TOOLS}),P{row})"
    )
    if ok is not None:
        ws[f"S{row}"] = ok


def _ok_prefill(row: int) -> str:
    return f"=AND(N{row}<=$B${R_RHO},N{row}<1E98)"


def _ok_session(row: int) -> str:
    return f"=AND(P{row}<=$B${R_WQ},P{row}<1E98)"


def _ok_sla(row: int) -> str:
    return (
        f"=AND(Q{row}<1E98,R{row}<1E98,"
        f"OR(Inputs!$D$77<=0,Q{row}<=Inputs!$D$77),"
        f"OR(Inputs!$D$78<=0,R{row}<=Inputs!$D$78))"
    )


def _ok_work(row: int) -> str:
    return f"=M{row}>=$B${R_LAM}"


def _bisection(ws, start: int, upper: str, ok_fn, shrink_when_ok: bool) -> None:
    """``shrink_when_ok`` keeps the lower half when the predicate holds (largest feasible b).

    The working-batch search passes False: the predicate ``C(b) >= λ`` holds on the
    upper side, and the result is the smallest such b.
    """
    for i in range(N_BISECT):
        row = start + i
        if i == 0:
            ws[f"B{row}"] = "=0"
            ws[f"C{row}"] = f"={upper}"
        else:
            prev = row - 1
            if shrink_when_ok:
                ws[f"B{row}"] = f"=IF(S{prev},D{prev},B{prev})"
                ws[f"C{row}"] = f"=IF(S{prev},C{prev},D{prev})"
            else:
                ws[f"B{row}"] = f"=IF(S{prev},B{prev},D{prev})"
                ws[f"C{row}"] = f"=IF(S{prev},D{prev},C{prev})"
        ws[f"D{row}"] = f"=(B{row}+C{row})/2"
        _write_state(ws, row, ok_fn(row))


def _lo(last: int) -> str:
    return f"IF(S{last},D{last},B{last})"


def _hi(last: int) -> str:
    return f"IF(S{last},D{last},C{last})"


def _style_calc(ws, sizing) -> None:
    calc = copy(sizing["D25"]._style)
    label = copy(sizing["A25"]._style)
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=19):
        for cell in row:
            if cell.value is None:
                continue
            text = cell.value
            label_cell = cell.column == 1 or (
                cell.column == 2 and isinstance(text, str) and not text.startswith("=")
            )
            if label_cell:
                cell._style = copy(label)
            elif isinstance(text, str) and text.startswith("="):
                cell._style = copy(calc)


def add_batch_inputs(wb) -> None:
    """Inputs the limit batch reads and the report generator fills."""
    ws = wb["Inputs"]
    rows = [
        (
            33,
            "Параллельные ветви одного запроса (P_par)",
            "CoT-SC и параллельные агенты. Каждая ветвь — отдельная сессия: "
            "память и батч считаются от S_sim · P_par. Последовательные вызовы — это K_calls.",
            1,
            "pcs",
        ),
        (
            93,
            "Допустимая загрузка prefill (ρ_pf^max)",
            "Предельный батч не поднимается выше точки, где доля времени prefill достигает этого порога.",
            0.85,
            "-",
        ),
        (
            94,
            "η_TP^bw (пусто — по таблице)",
            "Масштаб пропускной способности памяти на GPU экземпляра. Пусто: 1 при одном GPU, "
            "иначе таблица по числу GPU (NVLink, либо PCIe если интерконнект начинается с pcie).",
            None,
            "-",
        ),
        (
            95,
            "Интерконнект GPU",
            "nvlink, pcie4, pcie5, infiniband, roce. Пусто — класс берётся из названия GPU. "
            "Если тип связи не определить, η_TP^bw = 1 и результат помечается как неполные данные.",
            None,
            "-",
        ),
        (
            96,
            "Ожидание ответа",
            "sync — получатель ждёт ответ, проверяется частота сессии; async — очередь, частота не ограничивает батч.",
            "sync",
            "sync/async",
        ),
        (
            97,
            "Время вне модели на запрос (t_tools)",
            "Инструменты, оркестратор, сеть. Входит в задержку запроса и не увеличивает число GPU-серверов.",
            0,
            "s",
        ),
        (
            98,
            "К чему относится цель e2e",
            "call — один вызов модели; request — весь запрос (вызовы подряд и t_tools). По умолчанию request.",
            "request",
            "call/request",
        ),
        (
            99,
            "η_TP задан явно (1 — да)",
            "0 — коэффициент вычислений не задан. Вместе с пустым η_TP^bw и неизвестным типом связи "
            "это неполные данные; выгрузка из калькулятора проставляет 1, если η_TP был задан.",
            0,
            "0/1",
        ),
    ]
    for row, label, hint, value, unit in rows:
        ws.cell(row, 1).value = label
        ws.cell(row, 2).value = hint
        ws.cell(row, 3).value = "INPUT"
        ws.cell(row, 4).value = value
        ws.cell(row, 5).value = unit
        for col in range(1, 6):
            ws.cell(row, col)._style = copy(ws.cell(32 if row < 80 else 75, col)._style)

    ws["D63"] = ETA_MEM_DEFAULT
    hint = ws["B63"].value
    if isinstance(hint, str):
        hint = hint.replace(
            "Дефолт 0.36 — калиброван на vLLM FP8 фикстуре (TPOT 180 точек).",
            "Дефолт 0,50.",
        )
        ws["B63"] = hint.replace(" (§Е.6)", "").replace("§Е.6", "")
    ws["A72"] = "O_fixed (фиксированный объём чтения памяти за шаг)"
    ws["B72"] = (
        "ГиБ, читаемые из памяти на каждом шаге сверх весов и KV-кэша. "
        "Dense BF16: 0. MoE и FP8: обычно несколько ГиБ, уточняется двумя прогонами на листе Calibration."
    )

    _ensure_list(ws, "D96", '"sync,async"')
    _ensure_list(ws, "D98", '"call,request"')


def _ensure_list(ws, cell: str, formula: str) -> None:
    for dv in ws.data_validations.dataValidation:
        if cell in dv.sqref:
            dv.formula1 = formula
            return
    dv = DataValidation(type="list", formula1=formula, allow_blank=False)
    dv.add(cell)
    ws.add_data_validation(dv)


def patch_batch(wb) -> None:
    if "Iterations" in wb.sheetnames:
        del wb["Iterations"]
    if "Batch" in wb.sheetnames:
        del wb["Batch"]
    sizing = wb["Sizing"]
    ws = wb.create_sheet("Batch", index=wb.sheetnames.index("Sizing") + 1)
    ws["A1"] = "Предельный батч экземпляра"
    ws["A1"]._style = copy(sizing["A1"]._style)
    ws["A2"] = (
        "b — среднее число других вызовов, которые застаёт новый вызов; в работе одновременно b + 1. "
        "W(b) — время вызова, C(b) = b / W(b). Предельный батч — минимум ограничений по памяти, "
        "загрузке prefill, частоте сессии и SLA. Граница ищется делением отрезка пополам."
    )
    labels = {
        R_GPU: "GPU в группе TP",
        R_ETA: "η_TP^bw",
        R_BW: "BW экземпляра, ГБ/с",
        R_KKV: "k_KV",
        R_BHI: "Верх поиска батча",
        R_BMEM: "Предел по памяти KV (b_mem)",
        R_SSIM: "Сессии с учётом параллельных ветвей (S_sim · P_par)",
        R_RHO: "ρ_pf^max",
        R_THPF_C: "Th_pf по вычислениям, continuous",
        R_THPF_S: "Th_pf по вычислениям, static",
        R_THDEC: "Th_dec по вычислениям при одном вызове",
        R_SYNC: "Синхронное ожидание (1 — да)",
        R_TOOLS: "t_tools, с",
        R_SCOPE: "Цель e2e на весь запрос (1 — да)",
        R_LINK: "Класс интерконнекта",
        R_BLIM: "Предельный батч b_lim",
        R_CONSTRAINT: "Какое ограничение задаёт b_lim",
        R_CLIM: "C_lim, вызовов/с на экземпляр",
        R_FLUX: "Серверов по потоку",
        R_CAP: "Верхняя граница серверов (синхронное ожидание)",
        R_COMP: "Серверов по вычислениям",
        R_COLO: "Серверов по расчёту",
        R_BWORK: "Рабочий батч расчётного состояния",
        R_E2E0: "e2e одного вызова при b = 0, с",
        R_TTFT0: "TTFT при b = 0, с",
        R_Q0: "Доля цикла сессии при b = 0 без запаса",
        R_INCON: "Частота запросов недостижима (1 — да)",
        R_FREQ: "Запас по частоте недостижим (1 — да)",
        R_WQ: "Наибольшая допустимая задержка вызова W_q, с",
        R_LOW: "Мало памяти на экземпляр (1 — да)",
        R_SLA0: "SLA выполним при b = 0 (1 — да)",
        R_SLA_ON: "Искать предел по SLA (1 — да)",
        R_STATUS: "Статус результата",
    }
    for row, text in labels.items():
        ws.cell(row, 1).value = text

    ws[f"B{R_GPU}"] = "=Sizing!D11"
    ws[f"B{R_ETA}"] = _eta_formula()
    ws[f"B{R_BW}"] = f"=Inputs!D28*B{R_GPU}*B{R_ETA}"
    ws[f"B{R_KKV}"] = _k_kv_formula()
    ws[f"B{R_BHI}"] = "=MAX(0,Sizing!D15-1)"
    ws[f"B{R_BMEM}"] = (
        '=IF(Inputs!D96="async",Sizing!D15+1-2*SQRT(MAX(0,Sizing!D15)+1),Sizing!D15-1)'
    )
    ws[f"B{R_SSIM}"] = "=Inputs!D12*Inputs!D33"
    ws[f"B{R_RHO}"] = "=Inputs!D93"
    ws[f"B{R_THPF_C}"] = "=Sizing!D30"
    ws[f"B{R_THPF_S}"] = "=Sizing!D29"
    ws[f"B{R_THDEC}"] = _th_dec_formula()
    ws[f"B{R_SYNC}"] = '=IF(Inputs!D96="async",0,1)'
    ws[f"B{R_TOOLS}"] = "=Inputs!D97"
    ws[f"B{R_SCOPE}"] = '=IF(Inputs!D98="call",0,1)'
    ws[f"B{R_LINK}"] = _link_formula()

    ws["A28"] = "Состояние при b = 0"
    ws[f"D{R_STATE0}"] = "=0"
    _write_state(ws, R_STATE0, None)
    ws[f"B{R_E2E0}"] = f"=P{R_STATE0}"
    ws[f"B{R_TTFT0}"] = f"=Q{R_STATE0}"
    ws[f"B{R_Q0}"] = f"=Inputs!D75*(Inputs!D81*P{R_STATE0}+Inputs!D97)"
    ws[f"B{R_INCON}"] = f"=IF(AND(B{R_SYNC}=1,B{R_Q0}>1+1E-12),1,0)"
    ws[f"B{R_FREQ}"] = f"=IF(AND(B{R_SYNC}=1,B{R_INCON}=0,Inputs!D76*B{R_Q0}>1+1E-12),1,0)"
    ws[f"B{R_WQ}"] = (
        f"=IF(OR(Inputs!D75<=0,Inputs!D81<=0),0,"
        f"(1/(Inputs!D75*IF(B{R_FREQ}=1,1,Inputs!D76))-Inputs!D97)/Inputs!D81)"
    )
    ws[f"B{R_LOW}"] = f"=IF(B{R_BMEM}<=0,1,0)"
    ws[f"B{R_SLA0}"] = (
        f"=IF(AND(Q{R_STATE0}<1E98,R{R_STATE0}<1E98,"
        f"OR(Inputs!D77<=0,Q{R_STATE0}<=Inputs!D77),"
        f"OR(Inputs!D78<=0,R{R_STATE0}<=Inputs!D78)),1,0)"
    )
    ws[f"B{R_SLA_ON}"] = (
        f"=IF(AND(OR(Inputs!D77>0,Inputs!D78>0),B{R_INCON}=0,B{R_LOW}=0,B{R_SLA0}=1),1,0)"
    )

    ws["A41"] = "Предел по загрузке prefill"
    ws[f"A{R_PF_PROBE}"] = "На верхней границе"
    ws[f"D{R_PF_PROBE}"] = f"=$B${R_BHI}"
    _write_state(ws, R_PF_PROBE, _ok_prefill(R_PF_PROBE))
    _bisection(ws, R_PF0, f"$B${R_BHI}", _ok_prefill, shrink_when_ok=True)
    ws[f"A{R_BPF}"] = "b_pf"
    ws[f"B{R_BPF}"] = f"=IF(S{R_PF_PROBE},$B${R_BHI},{_lo(R_PF_LAST)})"

    ws["A85"] = "Предел по частоте сессии"
    ws[f"A{R_Q_PROBE}"] = "На границе prefill"
    ws[f"D{R_Q_PROBE}"] = f"=$B${R_BPF}"
    _write_state(ws, R_Q_PROBE, _ok_session(R_Q_PROBE))
    _bisection(ws, R_Q_SEARCH, f"$B${R_BPF}", _ok_session, shrink_when_ok=True)
    ws[f"A{R_BQ}"] = "b по частоте сессии"
    ws[f"B{R_BQ}"] = (
        f'=IF(OR(B{R_SYNC}=0,B{R_INCON}=1,B{R_LOW}=1),"",'
        f"IF(S{R_Q_PROBE},$B${R_BPF},{_lo(R_Q_LAST)}))"
    )

    ws["A129"] = "Предел по SLA"
    ws[f"A{R_SLA_PROBE}"] = "На границе prefill"
    ws[f"D{R_SLA_PROBE}"] = f"=$B${R_BPF}"
    _write_state(ws, R_SLA_PROBE, _ok_sla(R_SLA_PROBE))
    _bisection(ws, R_SLA_SEARCH, f"$B${R_BPF}", _ok_sla, shrink_when_ok=True)
    ws[f"A{R_BSLA}"] = "b по SLA"
    ws[f"B{R_BSLA}"] = f'=IF(B{R_SLA_ON}=0,"",IF(S{R_SLA_PROBE},$B${R_BPF},{_lo(R_SLA_LAST)}))'

    ws[f"A{R_LIM_CALC}"] = "b_lim"
    ws[f"B{R_LIM_CALC}"] = (
        f'=IF(B{R_INCON}=1,"",IF(B{R_LOW}=1,0,MIN(B{R_BMEM},B{R_BPF},'
        f'IF(B{R_BQ}="",1E99,B{R_BQ}),IF(B{R_BSLA}="",1E99,B{R_BSLA}))))'
    )
    ws[f"A{R_LIM_NAME}"] = "Ограничение"
    ws[f"B{R_LIM_NAME}"] = (
        f'=IF(B{R_LIM_CALC}="","",IF(B{R_LOW}=1,"memory",'
        f'IF(ABS(B{R_LIM_CALC}-B{R_BMEM})<1E-6,"memory",'
        f'IF(ABS(B{R_LIM_CALC}-B{R_BPF})<1E-6,"prefill",'
        f'IF(AND(B{R_BQ}<>"",ABS(B{R_LIM_CALC}-B{R_BQ})<1E-6),"session_rate","sla")))))'
    )

    ws[f"A{R_LIM_STATE}"] = "Состояние при b_lim"
    ws[f"D{R_LIM_STATE}"] = f'=IF(B{R_LIM_CALC}="",0,B{R_LIM_CALC})'
    _write_state(ws, R_LIM_STATE, None)
    ws[f"A{R_CLIM_CALC}"] = "C(b_lim)"
    ws[f"B{R_CLIM_CALC}"] = f'=IF(OR(B{R_LIM_CALC}="",B{R_LIM_CALC}<=0),0,M{R_LIM_STATE})'
    ws[f"A{R_FLUX_CALC}"] = "Поток"
    ws[f"B{R_FLUX_CALC}"] = (
        f'=IF(OR(B{R_LIM_CALC}="",B{R_LIM_CALC}<=0,B{R_CLIM_CALC}<=0,Sizing!D12<=0),"",'
        f"CEILING(B{R_SSIM}*Inputs!D89*Inputs!D76/(Sizing!D12*B{R_CLIM_CALC}),1))"
    )
    ws[f"A{R_CAP_CALC}"] = "Верх по сессиям"
    ws[f"B{R_CAP_CALC}"] = (
        f'=IF(OR(B{R_SYNC}=0,B{R_INCON}=1,Sizing!D12<=0,B{R_LIM_CALC}=""),"",'
        f"CEILING(B{R_SSIM}/(Sizing!D12*(FLOOR(MAX(B{R_LIM_CALC},0),1)+1))-1E-9,1))"
    )
    ws[f"A{R_COMP_CALC}"] = "Серверов по вычислениям"
    ws[f"B{R_COMP_CALC}"] = (
        f'=IF(OR(B{R_INCON}=1,B{R_LIM_CALC}=""),"",'
        f'IF(B{R_LIM_CALC}<=0,IF(B{R_SYNC}=1,B{R_CAP_CALC},""),'
        f'IF(B{R_CAP_CALC}="",B{R_FLUX_CALC},IF(B{R_FLUX_CALC}="",B{R_CAP_CALC},'
        f"MIN(B{R_FLUX_CALC},B{R_CAP_CALC})))))"
    )
    ws[f"A{R_COLO_CALC}"] = "max(память, вычисления)"
    ws[f"B{R_COLO_CALC}"] = f'=IF(B{R_COMP_CALC}="",Sizing!D22,MAX(Sizing!D22,B{R_COMP_CALC}))'
    ws[f"A{R_CAPPED}"] = "Итог упёрся в верхнюю границу сессий (1 — да)"
    ws[f"B{R_CAPPED}"] = (
        f'=IF(AND(B{R_COMP_CALC}<>"",B{R_CAP_CALC}<>"",B{R_COMP_CALC}=B{R_CAP_CALC},'
        f'B{R_COLO_CALC}=B{R_CAP_CALC},OR(B{R_FLUX_CALC}="",B{R_CAP_CALC}<=B{R_FLUX_CALC})),1,0)'
    )
    ws[f"A{R_LAM}"] = "Вызовов/с на экземпляр в расчётном состоянии"
    ws[f"B{R_LAM}"] = (
        f'=IF(OR(Sizing!D12<=0,B{R_COLO_CALC}="",B{R_COLO_CALC}<=0),0,'
        f"B{R_SSIM}*Inputs!D89*Inputs!D76/(Sizing!D12*B{R_COLO_CALC}))"
    )

    ws["A186"] = "Рабочий батч: наименьший b, при котором экземпляр успевает расчётную нагрузку"
    ws[f"A{R_WORK_PROBE}"] = "C на верхней границе"
    ws[f"D{R_WORK_PROBE}"] = f"=$B${R_BHI}"
    _write_state(ws, R_WORK_PROBE, _ok_work(R_WORK_PROBE))
    _bisection(ws, R_WORK0, f"$B${R_BHI}", _ok_work, shrink_when_ok=False)
    ws[f"A{R_BWORK_CALC}"] = "Рабочий батч"
    ws[f"B{R_BWORK_CALC}"] = (
        f'=IF(OR(B{R_COMP_CALC}="",B{R_LIM_CALC}=""),"",'
        f"IF(B{R_CAPPED}=1,FLOOR(MAX(B{R_LIM_CALC},0),1),"
        f"IF(B{R_LAM}<=0,0,"
        f"IF(S{R_WORK_PROBE}=FALSE,FLOOR(MAX(B{R_LIM_CALC},0),1),{_hi(R_WORK_LAST)}))))"
    )
    ws[f"A{R_WORK_STATE}"] = "Расчётное состояние"
    ws[f"D{R_WORK_STATE}"] = f'=IF(B{R_BWORK_CALC}="",0,B{R_BWORK_CALC})'
    _write_state(ws, R_WORK_STATE, None)

    # Echoes. Placed after the search so a reader of the top block sees the answers,
    # and so the formulas above do not depend on these cells.
    ws[f"B{R_BLIM}"] = f"=B{R_LIM_CALC}"
    ws[f"B{R_CONSTRAINT}"] = f"=B{R_LIM_NAME}"
    ws[f"B{R_CLIM}"] = f"=B{R_CLIM_CALC}"
    ws[f"B{R_FLUX}"] = f"=B{R_FLUX_CALC}"
    ws[f"B{R_CAP}"] = f"=B{R_CAP_CALC}"
    ws[f"B{R_COMP}"] = f"=B{R_COMP_CALC}"
    ws[f"B{R_COLO}"] = f"=B{R_COLO_CALC}"
    ws[f"B{R_BWORK}"] = f"=B{R_BWORK_CALC}"

    # Unset targets contribute 1, so MIN ignores them and a blank target never divides by zero.
    delta_ttft = f"IF(Inputs!D77<=0,1,(Inputs!D77-B{R_TTFT0})/Inputs!D77)"
    delta_e2e = f"IF(Inputs!D78<=0,1,(Inputs!D78-R{R_STATE0})/Inputs!D78)"
    sensitive = (
        f'OR(AND(B{R_LIM_NAME}="session_rate",B{R_WQ}>0,(B{R_WQ}-B{R_E2E0})/B{R_WQ}<0.1),'
        f'AND(B{R_LIM_NAME}="sla",OR(Inputs!D77>0,Inputs!D78>0),'
        f"MIN({delta_ttft},{delta_e2e})<0.1))"
    )
    bw_missing = 'AND(Inputs!D28<=0,OR(AND(Inputs!D65<=0,Inputs!D69="continuous"),Inputs!D66<=0))'
    link_missing = (
        f'AND(Sizing!D11>1,$B${R_LINK}="unknown",OR(Inputs!D99<>1,NOT(ISNUMBER(Inputs!D94))))'
    )
    incomplete = f"OR({bw_missing},{link_missing})"
    ws[f"B{R_STATUS}"] = (
        f'=IF({incomplete},"incomplete_data",'
        f'IF(B{R_INCON}=1,"input_inconsistent",'
        f'IF(B{R_LOW}=1,"low_instance_memory",'
        f'IF(AND(OR(Inputs!D77>0,Inputs!D78>0),B{R_INCON}=0,B{R_SLA0}=0),"sla_unreachable",'
        f'IF(B{R_FREQ}=1,"frequency_margin_unreachable",'
        f'IF(AND(B{R_INCON}=0,{sensitive}),"result_sensitive","ok"))))))'
    )

    ws.column_dimensions["A"].width = 62
    for col in "BCDEFGHIJKLMNOPQRS":
        ws.column_dimensions[col].width = 16
    ws.row_dimensions[1].height = 20
    _style_calc(ws, sizing)
    ws["A1"]._style = copy(sizing["A1"]._style)
    ws.freeze_panes = "B5"

    # Header of the state grid, written after styling so it keeps the header style.
    headers = [
        (2, "lo"),
        (3, "hi"),
        (4, "b"),
        (5, "b+1"),
        (6, "P_eff"),
        (7, "Th_pf mem"),
        (8, "Th_pf"),
        (9, "Th_dec compute"),
        (10, "Th_dec mem"),
        (11, "Th_dec"),
        (12, "W"),
        (13, "C"),
        (14, "ρ_pf"),
        (15, "T_wait"),
        (16, "e2e"),
        (17, "TTFT"),
        (18, "e2e запроса"),
        (19, "ограничение держится"),
    ]
    header_style = copy(sizing["A2"]._style)
    for column, title in headers:
        cell = ws.cell(3, column)
        cell.value = title
        cell._style = header_style


def patch_sizing_batch(wb) -> None:
    ws = wb["Sizing"]
    if "A42:F42" in {str(rng) for rng in ws.merged_cells.ranges}:
        ws.unmerge_cells("A42:F42")
    b = "Batch!"
    st = R_WORK_STATE
    ws["B22"] = "⌈S_sim · P_par / S_server⌉"
    ws["D22"] = "=IF(D21>0,CEILING(Inputs!D12*Inputs!D33/D21,1),0)"

    ws["A28"] = "Рабочий батч (расчётное состояние)"
    ws["B28"] = "Среднее число других вызовов в работе при расчётной нагрузке с запасом K_SLA"
    ws["D28"] = f'=IF({b}B{R_BWORK}="","",{b}B{R_BWORK})'
    ws["B31"] = "Ветвь памяти prefill при рабочем батче: BW экземпляра, k_KV, P_eff(b+1)"
    ws["D31"] = f'=IF({b}D{st}="",0,{b}G{st})'
    ws["D33"] = f'=IF({b}B{R_BWORK}="","",{b}H{st})'
    ws["B35"] = "Потолок decode по вычислениям на один вызов, делённый на число вызовов в работе"
    ws["D35"] = f'=IF({b}B{R_BWORK}="","",{b}I{st})'
    ws["B36"] = "Ветвь памяти decode: BW экземпляра и k_KV при n = b + 1 вызовах в работе"
    ws["D36"] = f'=IF({b}B{R_BWORK}="","",{b}J{st})'
    ws["D38"] = f'=IF({b}B{R_BWORK}="","",{b}K{st})'
    ws["B39"] = "C(b) = b / W(b) при рабочем батче"
    ws["D39"] = f'=IF({b}B{R_BWORK}="","",{b}M{st})'
    ws["B40"] = "Экземпляров на сервере × C(b_lim)"
    ws["D40"] = f"=D12*{b}B{R_CLIM}"
    ws["A41"] = "Серверов по потоку"
    ws["B41"] = "⌈S_sim · P_par · R_eff · K_SLA / (N · C(b_lim))⌉"
    ws["D41"] = f"={b}B{R_FLUX}"

    rows = [
        (42, "Предел батча по памяти KV", f"={b}B{R_BMEM}"),
        (43, "Предел батча по загрузке prefill", f"={b}B{R_BPF}"),
        (44, "Предел батча по частоте сессии", f"={b}B{R_BQ}"),
        (45, "Предел батча по SLA", f"={b}B{R_BSLA}"),
        (46, "Предельный батч b_lim", f"={b}B{R_BLIM}"),
        (47, "Ограничение, задающее b_lim", f"={b}B{R_CONSTRAINT}"),
        (48, "C(b_lim)", f"={b}B{R_CLIM}"),
        (49, "Верхняя граница числа серверов", f"={b}B{R_CAP}"),
        (50, "BW экземпляра, ГБ/с", f"={b}B{R_BW}"),
        (51, "k_KV", f"={b}B{R_KKV}"),
        (52, "η_TP^bw", f"={b}B{R_ETA}"),
    ]
    for row, label, formula in rows:
        ws.cell(row, 1).value = label
        ws.cell(row, 2).value = "Лист Batch"
        ws.cell(row, 3).value = "calc"
        ws.cell(row, 4).value = formula

    ws["A53"] = "Серверов по вычислениям"
    ws["B53"] = "Минимум из расчёта по потоку и верхней границы по сессиям"
    ws["D53"] = f"={b}B{R_COMP}"
    ws["A54"] = "Статус результата"
    ws["B54"] = (
        "ok, incomplete_data, input_inconsistent, low_instance_memory, "
        "sla_unreachable, frequency_margin_unreachable, result_sensitive"
    )
    ws["D54"] = f"={b}B{R_STATUS}"
    ws["A55"] = "b_lim (повтор для сводки)"
    ws["D55"] = "=D46"
    ws["B56"] = (
        "Справочный потолок decode по памяти экземпляра: N · BW_inst · η_mem / (T_dec · M_KV · k_KV)"
    )
    ws["D56"] = (
        f"=IF(AND(Inputs!D22>0,D7>0,{b}B{R_KKV}>0),"
        f"D12*{b}B{R_BW}*10^9*Inputs!D63/(Inputs!D22*D7*{b}B{R_KKV}*1024^3),0)"
    )
    ws["A57"] = "ρ_pf при рабочем батче"
    ws["B57"] = "Доля времени экземпляра в prefill. Сравнивается с ρ_pf^max при поиске предела."
    ws["D59"] = f'=IF({b}B{R_BWORK}="","",{b}Q{st})'
    ws["B59"] = (
        "Ожидание prefill + время prefill + время первого токена decode + постоянные накладные"
    )
    ws["D60"] = f'=IF(OR({b}B{R_BWORK}="",{b}K{st}<=0),"",Inputs!D22/{b}K{st})'
    ws["A61"] = "e2e одного вызова при b = 0"
    ws["B61"] = "Нижняя оценка: время вызова без очереди"
    ws["D61"] = f"={b}B{R_E2E0}"
    ws["A62"] = "e2e одного вызова при рабочем батче"
    ws["B62"] = "W(b) + ожидание prefill + постоянные накладные"
    ws["D62"] = f'=IF({b}B{R_BWORK}="","",{b}P{st})'
    ws["D63"] = (
        '=IF(Inputs!D77<=0,"n/a",IF(Inputs!D77<D59,"✗ FAIL",'
        'IF(D54="incomplete_data","n/a","✓ OK")))'
    )
    ws["B63"] = (
        "Цель TTFT не ниже расчётного TTFT; при неполных данных прохождение не засчитывается"
    )
    ws["D64"] = (
        f'=IF(Inputs!D78<=0,"n/a",IF(Inputs!D78<{b}R{st},"✗ FAIL",'
        f'IF(D54="incomplete_data","n/a","✓ OK")))'
    )
    ws["B64"] = "Цель e2e не ниже задержки выбранного объекта (вызов или весь запрос)"
    ws["A65"] = "TTFT при b = 0"
    ws["D65"] = f"={b}B{R_TTFT0}"
    ws["A67"] = "Серверов по расчёту"
    ws["B67"] = "max(серверы по памяти, серверы по вычислениям)"
    ws["D67"] = f"={b}B{R_COLO}"
    ws["D70"] = "=D28"
    ws["B70"] = "Тот же рабочий батч, что и в расчётном состоянии"
    ws["D71"] = "=D38"
    ws["D72"] = "=D62"
    fail = (
        "✗ FAIL — см. Приложение Б: Б.1 увеличить Z, Б.2 квантизация (FP8/INT4), "
        "Б.3 сократить SL, Б.4 сократить T_dec, Б.5 меньшая модель, Б.6 лучший GPU, "
        "Б.7 смягчить SLA"
    )
    ws["D73"] = (
        '=IF(D13<>"✓ OK","✗ FAIL: модель не помещается на сервер",'
        'IF(LEFT(Inputs!D92,1)="✗",Inputs!D92,'
        'IF(AND(Inputs!D77<=0,Inputs!D78<=0),"n/a: цели SLA не заданы",'
        f'IF(OR(AND(Inputs!D77>0,Inputs!D77<D59),AND(Inputs!D78>0,Inputs!D78<{b}R{st})),"{fail}",'
        'IF(D54="incomplete_data","n/a: неполные данные, прохождение SLA не засчитывается",'
        '"✓ OK: конфигурация удовлетворяет SLA")))))'
    )
    ws["B76"] = "S_sim · P_par · R_eff · K_SLA · 60; R_eff = R · K_calls"
    ws["D76"] = "=Inputs!D12*Inputs!D33*Inputs!D89*Inputs!D76*60"
    ws["B77"] = "S_sim · P_par · R_eff · 60"
    ws["D77"] = "=Inputs!D12*Inputs!D33*Inputs!D89*60"
    ws["D82"] = "=CEILING(Inputs!D12*Inputs!D33*Inputs!D76,1)"


def patch_calibration_batch(wb) -> None:
    ws = wb["Calibration"]
    p = _p_eff
    ws["B12"] = (
        "η_mem = Th₁ / (N · BS) · (P_eff(BS)·10⁹·B_quant + BS·M_KV·k_KV·1024³ + O_fixed·1024³) "
        "/ (BW_inst·10⁹). Это значение подставляется в поле η_mem калькулятора."
    )
    ws["D12"] = (
        f"=IF(AND(D7>0,Batch!B{R_BW}>0,Sizing!D12>0),"
        f"D8*({p('D7')}*10^9*Inputs!D54+D7*D11*Batch!B{R_KKV}*1024^3+Inputs!D72*1024^3)"
        f"/(Batch!B{R_BW}*10^9*D7*Sizing!D12),0)"
    )
    ws["A17"] = (
        "Введите второй decode-прогон с тем же prompt и output и сильно другим BS "
        "(в 4–20 раз). Два прогона дают O_fixed и η_mem. Для dense BF16 O_fixed обычно 0. "
        "Для MoE и FP8 он часто ненулевой."
    )
    ws["B20"] = "Трафик прогона 1 без O_fixed: P_eff·B_quant·10⁹ + BS·M_KV·k_KV·1024³"
    ws["D20"] = f"={p('D7')}*10^9*Inputs!D54+D7*D11*Batch!B{R_KKV}*1024^3"
    ws["B21"] = "То же для прогона 2. M_KV общее: длина контекста двух прогонов совпадает."
    ws["D21"] = f"={p('D18')}*10^9*Inputs!D54+D18*D11*Batch!B{R_KKV}*1024^3"
    ws["A25"] = "η_mem (из двух прогонов)"
    ws["B25"] = (
        "η_mem = t₁ · (D₁ + O_fixed·1024³) / (BW_inst·10⁹). "
        "При O_fixed = 0 совпадает с одноточечной калибровкой. Подставляется в поле η_mem."
    )
    ws["D25"] = f"=IF(AND(D22>0,Batch!B{R_BW}>0),D22*(D20+D24*1024^3)/(Batch!B{R_BW}*10^9),0)"
    ws["B26"] = (
        "Годный фит: |t₁−t₂|/max(t₁,t₂) ≥ 20%, O_fixed ≥ 0, η_mem между 0 и 1. "
        "Иначе разведите BS прогонов и проверьте GPU, модель и квантизацию."
    )
    ws["D26"] = (
        "=IF(AND(D22>0,D23>0),IF(ABS(D22-D23)/MAX(D22,D23)<0.2,"
        '"⚠ t₁ и t₂ слишком близки (< 20%): возьмите более разные BS",'
        'IF(D24<0,"⚠ O_fixed < 0 — dense-модель или шум: примите O_fixed = 0 и одноточечный η_mem",'
        'IF(OR(D25<=0,D25>=1),"⚠ η_mem вне (0, 1): проверьте GPU, модель и квантизацию",'
        '"✓ годный фит: подставьте O_fixed и η_mem в поля калькулятора"))),'
        '"(введите оба прогона)")'
    )


def patch_summary_batch(wb) -> None:
    ws = wb["Summary"]
    ws["A12"] = "Статус расчёта"
    ws["B12"] = (
        '=IF(Sizing!D54="ok","✓ OK",'
        'IF(Sizing!D54="incomplete_data","неполные данные, не для бюджета",'
        'IF(Sizing!D54="input_inconsistent","частота запросов сессии недостижима",'
        'IF(Sizing!D54="low_instance_memory","мало памяти на экземпляр",'
        'IF(Sizing!D54="sla_unreachable","SLA недостижим даже без нагрузки",'
        'IF(Sizing!D54="frequency_margin_unreachable","запас по частоте недостижим",'
        'IF(Sizing!D54="result_sensitive","результат чувствителен к входам",Sizing!D54)))))))'
    )
    ws["B49"] = "=Sizing!D63"
    ws["B50"] = "=Sizing!D64"
    ws["A54"] = "Серверов по потоку"
    ws["A55"] = "Серверов по вычислениям"
    ws["A56"] = "Итого серверов"


def is_batch_model(wb) -> bool:
    if "Batch" not in wb.sheetnames or "Iterations" in wb.sheetnames:
        return False
    title = wb["Batch"]["A1"].value
    single = wb["Calibration"]["D12"].value or ""
    two = wb["Calibration"]["D25"].value or ""
    return (
        isinstance(title, str)
        and title.startswith("Предельный батч")
        and f"Batch!B{R_BW}" in single
        and f"Batch!B{R_KKV}" in single
        and f"Batch!B{R_BW}" in two
        and "η_core" not in str(wb["Calibration"]["A25"].value)
    )
