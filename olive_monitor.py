# [예약] 옵션 칸 안에서 쓰는 느슨한 기준
PREORDER_RE = re.compile(r"예약\s*(?:판매|배송|구매|주문|\d{1,2}\s*[./월])|순차\s*(?:적으로\s*)?(?:배송|발송|출고)")
# [예약] 페이지 전체에서 쓰는 엄격한 기준
PAGE_PREORDER_RE = re.compile(r"\d{1,2}\s*[./월]\s*\d{1,2}.{0,12}순차\s*(?:배송|발송|출고)|예약\s*(?:판매|배송|구매|주문|\d{1,2}\s*[./월])")
PRICE_START_RE = re.compile(r"^(?:\d+\s*%|\d[\d,]*\s*원)")


def parse_options(text, preorders=None):
    """옵션 패널의 글자에서 {옵션이름: 품절여부} 를 뽑는다. preorders 에는 예약 옵션을 채운다."""
    marker = "옵션을 선택해"
    if marker in text:
        rest = text.split(marker, 1)[1]
        text = rest.split("\n", 1)[1] if "\n" in rest else ""
    text = text.split("구매수량")[0]

    src = [l.strip() for l in text.splitlines() if l.strip()]
    rows, cur = [], None
    for i, line in enumerate(src):
        is_note = bool(PRICE_RE.search(line) or NOISE_RE.search(line))
        # [예약] 예약 문구는 바로 다음 줄이 가격이면 옵션 이름, 아니면 안내 문구
        if PREORDER_RE.search(line) and not PRICE_RE.search(line):
            is_note = not (i + 1 < len(src) and PRICE_START_RE.search(src[i + 1]))
        if is_note:
            if cur is not None:
                cur["lines"].append(line)
        else:
            cur = {"name": line, "lines": []}
            rows.append(cur)

    options = {}
    if preorders is not None:
        preorders.clear()
    for r in rows:
        joined = " ".join(r["lines"])
        if not PRICE_RE.search(joined):
            continue
        options[r["name"]] = ("품절" in joined) or ("재입고" in joined)
        if preorders is not None:
            notes = [l for l in [r["name"], *r["lines"]] if PREORDER_RE.search(l)]
            if notes:
                preorders[r["name"]] = " / ".join(notes)
    return options


def read_options(page, preorders):
    """옵션 상품이면 ({옵션: 품절여부}, 디버그글자), 옵션 없는 상품이면 None."""
    loc = page.get_by_text("옵션을 선택해")
    header = None
    for i in range(min(loc.count(), 5)):
        if loc.nth(i).is_visible():
            header = loc.nth(i)
            break
    if header is None:
        return None

    def box_text():
        box = header.locator("xpath=ancestor::*[contains(., '원')][1]")
        return box.inner_text() if box.count() else ""

    text = box_text()
    options = parse_options(text, preorders)
    if options:
        return options, text[:80]

    header.click()
    page.wait_for_timeout(700)
    text = box_text()
    options = parse_options(text, preorders)
    if options:
        return options, text[:80]

    body = page.inner_text("body")
    return parse_options(body, preorders), text[:80]


class NoStockInfo(Exception):
    """페이지는 열렸지만 재고 상태를 판단할 수 없는 경우 (판매종료 등)"""
    pass


def read_page_preorder(page, name):
    """[예약] 배송 안내나 상품명에 있는 상품 전체 예약 문구. 없으면 빈 문자열."""
    lines = [l.strip() for l in page.inner_text("body").splitlines()]
    notes = [l for l in lines if len(l) <= 50 and PAGE_PREORDER_RE.search(l)]
    if PAGE_PREORDER_RE.search(name):
        notes.insert(0, name)
    return " / ".join(dict.fromkeys(notes))


def get_stock(page, goods_no):
    open_page(page, detail_url(goods_no))
    name = get_name(page)
    page_pre = read_page_preorder(page, name)   # [예약] 옵션 목록을 열기 전에 확인
    preorders = {}
    res = read_options(page, preorders)
    if page_pre:
        preorders[""] = page_pre

    if res is None:
        btns = [t.strip() for t in page.locator("button").all_inner_texts()]
        if any(k in t for t in btns for k in ("바로구매", "구매하기", "예약구매", "예약주문")):
            return {"name": name, "soldout": False, "options": {}, "preorder": preorders}
        if any("품절" in t for t in btns):
            return {"name": name, "soldout": True, "options": {}, "preorder": preorders}
        raise NoStockInfo("재고 상태를 판단할 수 없음 (구매 버튼을 못 찾음)")

    options, debug = res
    if not options:
        raise RuntimeError(f"옵션 목록을 읽지 못함: {debug!r}")
    return {"name": name, "soldout": all(options.values()), "options": options, "preorder": preorders}


def stock_label(so):
    return "확인 못함" if so is None else ("🔴 품절" if so else "🟢 판매중")


def describe_stock(s, g):
    pre = "".join(f" | 예약 {f'[{k}] ' if k else ''}{v}" for k, v in s["preorder"].items())
    if s["options"]:
        desc = ", ".join(f"{n}({'품절' if v else '판매중'})" for n, v in s["options"].items())
        return f"{s['name']} ({g}) 옵션 {len(s['options'])}개: {desc}{pre}"
    return f"{s['name']} ({g}) {'품절' if s['soldout'] else '판매중'} (옵션 없음){pre}"


def get_stock_with_429_retry(page, g, label):
    """429가 뜨면 잠깐 기다렸다가 같은 상품을 다시 시도. 다른 오류는 그대로 올려보냄."""
    for attempt in range(RETRY_429 + 1):
        try:
            return get_stock(page, g)
        except NoStockInfo:
            raise
        except Exception as e:
            is_429 = "HTTP 429" in str(e)
            if not is_429 or attempt >= RETRY_429 or time.time() - T0 > TIME_LIMIT:
                raise
            wait = random.uniform(*WAIT_429)
            log(f"{label} {g} 요청 제한(429) → {wait:.0f}초 후 다시 시도 ({attempt + 1}/{RETRY_429})")
            time.sleep(wait)


def run_stock(page, prev):
    log(f"[재고 모드] 상품 {len(GOODS)}개")
    stock, fails = {}, {}
    no_info = set()
    consec_fail = 0
    stopped = None

    for i, g in enumerate(GOODS, 1):
        if time.time() - T0 > TIME_LIMIT:
            stopped = f"시간 제한 ({i - 1}/{len(GOODS)}개 확인 후 중단)"
            break
        if consec_fail >= MAX_CONSEC_FAIL:
            stopped = f"연속 {consec_fail}회 실패 → 접속 차단 의심 ({i - 1}/{len(GOODS)}개 확인 후 중단)"
            break
        label = f"[{i}/{len(GOODS)}]"
        try:
            stock[g] = get_stock_with_429_retry(page, g, label)
            consec_fail = 0
            log(f"{label} {describe_stock(stock[g], g)}")
        except NoStockInfo as e:
            consec_fail = 0
            no_info.add(g)
            fails[g] = str(e)[:100]
            log(f"{label} {g} 판단 불가: {str(e)[:100]}")
        except Exception as e:
            consec_fail += 1
            fails[g] = str(e)[:100]
            log(f"{label} {g} 실패: {str(e)[:100]}")
        time.sleep(random.uniform(*GAP))

    # ---------- 실패한 상품 마지막에 한 번 더 시도 ----------
    retry = [g for g in GOODS if g in fails and g not in no_info]
    if retry and not stopped:
        log(f"실패 상품 {len(retry)}개 재시도")
        time.sleep(random.uniform(3, 5))
        for g in retry:
            if time.time() - T0 > TIME_LIMIT:
                log("재시도 중 시간 제한 → 재시도 중단")
                break
            try:
                stock[g] = get_stock_with_429_retry(page, g, "[재시도]")
                fails.pop(g, None)
                log(f"[재시도 성공] {describe_stock(stock[g], g)}")
            except Exception as e:
                fails[g] = str(e)[:100]
                log(f"[재시도 실패] {g}: {str(e)[:100]}")
            time.sleep(random.uniform(*GAP))

    old_items = prev["items"]
    prev_errors = prev["errors"]
    now_items, now_errors, blocks = {}, {}, []
    changed_cnt = 0
    pre_cnt = 0

    for g in GOODS:
        old = old_items.get(g, {})
        if g in stock:
            s = stock[g]
            cur = {"name": s["name"] or old.get("name", ""), "soldout": s["soldout"], "options": s["options"]}
        else:
            cur = {"name": old.get("name", ""), "soldout": old.get("soldout"), "options": old.get("options", {})}
            if g in fails:
                now_errors[g] = fails[g]
            elif g in prev_errors:
                now_errors[g] = prev_errors[g]

        # [예약] 이전 상태와 비교
        old_pre = old.get("preorder")
        if not isinstance(old_pre, dict):
            old_pre = {}
        cur["preorder"] = stock[g]["preorder"] if g in stock else old_pre
        pre_changed = g in stock and set(cur["preorder"]) != set(old_pre)
        pre_cnt += pre_changed
        now_items[g] = cur

        changed = (old.get("soldout"), old.get("options", {})) != (cur["soldout"], cur["options"])
        if changed and g in stock:
            changed_cnt += 1
        if not (changed or pre_changed or ALWAYS) or g not in stock:
            continue
        if changed and g in old_items:
            tag = "⚠️ 변화 "
        elif pre_changed:
            tag = "📅 예약판매 "
        else:
            tag = ""
        title = f"{cur['name']} ({g})" if cur["name"] else g
        lines = [f"{tag}{title}"]
        opts = cur["options"] or {}
        if opts:
            sold = sum(1 for v in opts.values() if v)
            lines.append(f"  · 재고: 옵션 {len(opts)}개 중 {sold}개 품절 ({stock_label(cur['soldout'])})")
            old_opts = old.get("options") or {}
            for oname, v in opts.items():
                mark = ""
                if oname in old_opts and old_opts[oname] != v:
                    mark = f" ← 변화 (이전: {'품절' if old_opts[oname] else '판매중'})"
                pre = " · 📅 예약판매" if oname in cur["preorder"] else ""
                lines.append(f"      - {oname}: {stock_label(v)}{pre}{mark}")
        else:
            prev_label = f" (이전: {stock_label(old.get('soldout'))})" if changed and g in old_items else ""
            lines.append(f"  · 재고: {stock_label(cur['soldout'])}{prev_label}")
        # [예약] 상품 전체 예약 표시 / 종료 표시
        if cur["preorder"] and not any(k in opts for k in cur["preorder"]):
            lines.append("  · 📅 예약판매중")
        elif old_pre and not cur["preorder"]:
            lines.append("  · 📦 예약판매 종료")
        lines.append(f"  {detail_url(g)}")
        blocks.append("\n".join(lines))

    err_lines = []
    for g, msg in fails.items():
        if prev_errors.get(g) != msg:
            label = now_items[g].get("name") or g
            err_lines.append(f"{label} ({g}) 재고 실패: {msg}")
    if stopped:
        err_lines.append(f"중단: {stopped}")
        log(f"중단: {stopped}")
    if err_lines:
        shown = err_lines[:10]
        extra = f"\n...외 {len(err_lines) - 10}건" if len(err_lines) > 10 else ""
        blocks.append("❗ 확인 실패/중단 (이전 값 유지)\n" + "\n".join(shown) + extra)

    has_issue = bool(changed_cnt or pre_cnt or err_lines)

    # ALWAYS_NOTIFY=1이면 변화가 없어도 상품별 한 줄 요약을 붙임
    summary_lines = []
    if ALWAYS:
        for g in GOODS:
            if g not in stock:
                continue
            it = now_items[g]
            opts = it["options"] or {}
            extra = f" (옵션 {len(opts)}개 중 {sum(opts.values())}개 품절)" if opts else ""
            if it["preorder"]:
                extra += " (📅 예약판매중)"
            summary_lines.append(f"· {it['name'] or g}: {stock_label(it['soldout'])}{extra}")

    if SUMMARY_FILE:
        Path(SUMMARY_FILE).write_text(json.dumps(
            {"goods": len(GOODS), "checked": len(stock), "issue": has_issue, "lines": summary_lines},
            ensure_ascii=False))

    ts = now_ts()
    if has_issue:
        send_slack(f"📦 [올리브영 재고 {ts}] 상품 {len(GOODS)}개 확인", blocks)
    elif SUMMARY_FILE:
        log("변화 없음 → 통합 알림 job에서 한 번에 전송")
    elif ALWAYS or NOTIFY_NO_CHANGE:
        msg = f"✅ [올리브영 재고 {ts}] 상품 {len(GOODS)}개 체크했으나 변경점이 없습니다. (재고 확인 {len(stock)}개)"
        if summary_lines:
            msg += "\n" + "\n".join(summary_lines)
        post_slack(msg)
    else:
        log("변화 없음 (알림 생략)")

    return {"items": now_items, "errors": now_errors}
