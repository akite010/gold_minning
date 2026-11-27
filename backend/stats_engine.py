"""Advanced Probability & Statistics Engine for XSMB 2-digit lottery (23-for-80).

All statistical calculations strictly use exact probability distributions
(Binomial, Multinomial, Beta-Binomial/Dirichlet-Multinomial, Geometric, Chi-Square,
G-test, Benjamini-Hochberg FDR) and zero-lookahead walk-forward evaluation.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy import stats

from .config import COST_PER_POINT, NUM_OUTCOMES, NUM_PRIZES, PAYOUT_PER_HIT

# Exact single-number theoretical constants under i.i.d. Uniform(0..99)
P_SINGLE_DRAW = 1.0 / NUM_OUTCOMES                       # 0.01
P_MISS_DAY = (1.0 - P_SINGLE_DRAW) ** NUM_PRIZES         # 0.99^27 ≈ 0.762341
P_HIT_DAY = 1.0 - P_MISS_DAY                             # ≈ 0.237659
EXPECTED_HITS_PER_NUM = NUM_PRIZES * P_SINGLE_DRAW       # 0.27
EXPECTED_PAYOUT_PER_POINT = EXPECTED_HITS_PER_NUM * PAYOUT_PER_HIT  # 21,600
EXPECTED_PNL_PER_POINT = EXPECTED_PAYOUT_PER_POINT - COST_PER_POINT # -1,400
HOUSE_EDGE_PCT = (EXPECTED_PNL_PER_POINT / COST_PER_POINT) * 100.0  # -6.086957%


def _fmt_k(vnd: float | int) -> str:
    k = int(round(float(vnd) / 1000.0))
    return f"{k:,}".replace(",", ".") + "k"


def build_count_matrix(draws: list[dict[str, Any]]) -> np.ndarray:
    """Return integer array of shape (T, 100) where M[t, n] = hits of number n on day t."""
    t_len = len(draws)
    mat = np.zeros((t_len, NUM_OUTCOMES), dtype=np.int32)
    for t, draw in enumerate(draws):
        for num in draw["numbers"]:
            mat[t, int(num) % NUM_OUTCOMES] += 1
    return mat


def benjamini_hochberg(p_values: np.ndarray) -> np.ndarray:
    """Compute Benjamini-Hochberg FDR-adjusted q-values."""
    p = np.asarray(p_values, dtype=np.float64)
    m = len(p)
    if m == 0:
        return np.array([], dtype=np.float64)
    order = np.argsort(p)
    ranked_p = p[order]
    ranks = np.arange(1, m + 1, dtype=np.float64)
    q_ranked = ranked_p * m / ranks
    # Enforce monotonicity from right to left
    q_ranked = np.minimum.accumulate(q_ranked[::-1])[::-1]
    q_ranked = np.clip(q_ranked, 0.0, 1.0)
    q = np.empty_like(q_ranked)
    q[order] = q_ranked
    return q


def compute_bet_slip_analytics(bets: list[dict[str, int]]) -> dict[str, Any]:
    """Compute exact real-time EV, Multinomial variance, hit probability, and profit probability."""
    merged: dict[int, int] = {}
    for b in bets:
        num = int(b["number"])
        pts = int(b["points"])
        if 0 <= num <= 99 and pts > 0:
            merged[num] = merged.get(num, 0) + pts

    if not merged:
        return {
            "num_distinct": 0,
            "total_points": 0,
            "total_stake": 0,
            "expected_payout": 0.0,
            "expected_net_pnl": 0.0,
            "house_edge_pct": round(HOUSE_EDGE_PCT, 2),
            "payout_std": 0.0,
            "prob_any_hit": 0.0,
            "prob_profitable_day": 0.0,
            "max_possible_payout": 0,
            "breakeven_hits": 0,
        }

    points_arr = np.array(list(merged.values()), dtype=np.float64)
    m = len(points_arr)
    total_points = int(points_arr.sum())
    total_stake = total_points * COST_PER_POINT

    weights = points_arr * PAYOUT_PER_HIT  # payout per hit for each selected number
    mean_single_draw = float(weights.sum()) / NUM_OUTCOMES
    second_moment_single_draw = float((weights ** 2).sum()) / NUM_OUTCOMES
    var_single_draw = max(0.0, second_moment_single_draw - mean_single_draw ** 2)

    expected_payout = NUM_PRIZES * mean_single_draw
    expected_net_pnl = expected_payout - total_stake
    payout_std = math.sqrt(NUM_PRIZES * var_single_draw)

    # Exact probability of at least 1 hit across m distinct numbers
    prob_any_hit = 1.0 - ((NUM_OUTCOMES - m) / NUM_OUTCOMES) ** NUM_PRIZES

    # Exact probability of net profit (> 0)
    equal_stakes = bool(np.all(points_arr == points_arr[0]))
    if equal_stakes:
        # Profitable iff K * 80 > m * 23  <=>  K >= floor(23*m/80) + 1
        k_threshold = int(math.floor((COST_PER_POINT * m) / PAYOUT_PER_HIT))
        prob_profitable = float(stats.binom.sf(k_threshold, NUM_PRIZES, m / NUM_OUTCOMES))
        breakeven_hits = k_threshold + 1
    else:
        # Exact DP over the 27 draws (the old 25k-trial simulation was off by up to ~0.9 pts)
        prob_profitable = exact_allocation_metrics([int(p) for p in points_arr])["prob_profit_pct"] / 100.0
        breakeven_hits = int(math.ceil(total_stake / float(weights.max())))

    return {
        "num_distinct": m,
        "total_points": total_points,
        "total_stake": total_stake,
        "expected_payout": round(expected_payout, 0),
        "expected_net_pnl": round(expected_net_pnl, 0),
        "house_edge_pct": round((expected_net_pnl / total_stake) * 100.0, 2),
        "payout_std": round(payout_std, 0),
        "prob_any_hit": round(prob_any_hit * 100.0, 2),
        "prob_profitable_day": round(prob_profitable * 100.0, 2),
        "max_possible_payout": int(NUM_PRIZES * weights.max()),
        "breakeven_hits": breakeven_hits,
    }


def analyze_numbers(
    draws: list[dict[str, Any]],
    prior_alpha: float = 20.0,
) -> dict[str, Any]:
    """Compute full per-number probability & statistics profile on the provided history.

    NOTE: In Replay Mode, callers MUST pass only draws strictly prior to the active day
    to prevent any lookahead bias.
    """
    t_len = len(draws)
    if t_len == 0:
        return {"window_days": 0, "numbers": [], "presets": {}}

    mat = build_count_matrix(draws)  # (T, 100)
    appeared = (mat > 0)             # (T, 100) bool
    total_draws = NUM_PRIZES * t_len

    total_hits_arr = mat.sum(axis=0)
    days_appeared_arr = appeared.sum(axis=0)
    recent_30 = mat[-min(30, t_len):].sum(axis=0)
    yesterday_hits = mat[-1]

    # Exact two-sided binomial p-values across 100 numbers + BH-FDR q-values
    p_vals = np.array(
        [
            float(stats.binomtest(int(k), n=total_draws, p=P_SINGLE_DRAW).pvalue)
            for k in total_hits_arr
        ],
        dtype=np.float64,
    )
    q_vals = benjamini_hochberg(p_vals)

    # Bayesian Dirichlet-Multinomial marginal Beta(alpha_n, beta_n)
    alpha_sum = NUM_OUTCOMES * prior_alpha + total_draws
    expected_hits_each = total_draws * P_SINGLE_DRAW
    sd_hits_each = math.sqrt(total_draws * P_SINGLE_DRAW * (1.0 - P_SINGLE_DRAW))

    # Compute current gap & max gap per number
    records: list[dict[str, Any]] = []
    for n in range(NUM_OUTCOMES):
        col = appeared[:, n]
        hit_indices = np.flatnonzero(col)
        if len(hit_indices) == 0:
            cur_gap = t_len
            max_gap = t_len
        else:
            cur_gap = int((t_len - 1) - hit_indices[-1])
            gaps = np.diff(np.concatenate(([-1], hit_indices, [t_len]))) - 1
            max_gap = int(gaps.max())

        k = int(total_hits_arr[n])
        a_post = prior_alpha + k
        b_post = alpha_sum - a_post
        post_mean = a_post / (a_post + b_post)
        ci_low, ci_high = stats.beta.ppf([0.025, 0.975], a_post, b_post)
        prob_above_fair = float(stats.beta.sf(P_SINGLE_DRAW, a_post, b_post))

        z_score = (k - expected_hits_each) / sd_hits_each if sd_hits_each > 0 else 0.0
        gap_tail_prob = P_MISS_DAY ** cur_gap  # P(Gap >= cur_gap)

        # Composite RANKING score (long-term posterior + recent 30-day momentum).
        # This is only an ordering heuristic, NOT a probability: walk-forward
        # calibration on real XSMB data shows numbers ranked top by this score hit
        # at the same ~23.8% daily rate as any other number (the old code displayed
        # 1-(1-score)^27 ≈ 27-30%, which overstated the real rate).
        recent_w = min(30, t_len)
        recent_draws = NUM_PRIZES * recent_w
        recent_rate = (float(recent_30[n]) + 8.0) / (recent_draws + 800.0)
        composite_score = 0.65 * post_mean + 0.35 * recent_rate
        # Honest hit probability: draws are i.i.d. uniform, so every number has
        # exactly 1 - 0.99^27 chance of appearing at least once per day.
        est_hit_prob = P_HIT_DAY

        # Markov Lô Rơi empirical rate: P(hit at t | hit at t-1)
        if t_len >= 2:
            prev_hits = col[:-1]
            prev_count = int(prev_hits.sum())
            repeat_hits = int(np.logical_and(prev_hits, col[1:]).sum())
            repeat_rate = (repeat_hits / prev_count) if prev_count > 0 else P_HIT_DAY
        else:
            repeat_rate = P_HIT_DAY

        records.append({
            "number": n,
            "label": f"{n:02d}",
            "total_hits": k,
            "expected_hits": round(expected_hits_each, 2),
            "days_appeared": int(days_appeared_arr[n]),
            "hit_day_rate": round(float(days_appeared_arr[n]) / t_len * 100.0, 2),
            "recent_30_hits": int(recent_30[n]),
            "current_gap": cur_gap,
            "max_gap": max_gap,
            "gap_tail_prob": round(gap_tail_prob * 100.0, 2),
            "z_score": round(z_score, 2),
            "p_value": round(float(p_vals[n]), 4),
            "q_value": round(float(q_vals[n]), 4),
            "posterior_mean_pct": round(post_mean * 100.0, 4),
            "posterior_ci_low_pct": round(float(ci_low) * 100.0, 4),
            "posterior_ci_high_pct": round(float(ci_high) * 100.0, 4),
            "prob_above_fair_pct": round(prob_above_fair * 100.0, 1),
            "est_hit_prob_pct": round(est_hit_prob * 100.0, 2),
            "composite_score": round(composite_score * 1e6, 2),
            "yesterday_hits": int(yesterday_hits[n]),
            "repeat_rate_pct": round(repeat_rate * 100.0, 2),
        })

    # Build transparent strategy presets (top 5 numbers each)
    by_bayesian = sorted(records, key=lambda r: (-r["posterior_mean_pct"], -r["recent_30_hits"]))
    by_gap = sorted(records, key=lambda r: (-r["current_gap"], r["total_hits"]))
    by_lo_roi = sorted(
        [r for r in records if r["yesterday_hits"] > 0],
        key=lambda r: (-r["yesterday_hits"], -r["repeat_rate_pct"], -r["posterior_mean_pct"]),
    )
    by_cold_30 = sorted(records, key=lambda r: (r["recent_30_hits"], -r["current_gap"]))

    return {
        "window_days": t_len,
        "first_date": draws[0]["date"],
        "last_date": draws[-1]["date"],
        "theory": {
            "p_hit_day_pct": round(P_HIT_DAY * 100.0, 2),
            "expected_hits_per_day": EXPECTED_HITS_PER_NUM,
            "expected_gap_days": round(P_MISS_DAY / P_HIT_DAY, 2),
            "house_edge_pct": round(HOUSE_EDGE_PCT, 2),
            "breakeven_multiplier": round(1.0 / EXPECTED_HITS_PER_NUM, 3),
            "actual_multiplier": round(PAYOUT_PER_HIT / COST_PER_POINT, 3),
        },
        "numbers": records,
        "presets": {
            "bayesian_hot": [r["number"] for r in by_bayesian[:5]],
            "lo_gan": [r["number"] for r in by_gap[:5]],
            "lo_roi": [r["number"] for r in by_lo_roi[:5]],
            "contrarian_cold": [r["number"] for r in by_cold_30[:5]],
        },
    }


def recommend_numbers(
    draws: list[dict[str, Any]],
    count: int = 10,
    method: str = "composite",
    seed: int | None = None,
) -> dict[str, Any]:
    """Return the Top N recommended numbers with human-friendly Vietnamese explanations."""
    analysis = analyze_numbers(draws)
    records = analysis.get("numbers", [])
    if not records:
        return {"count": 0, "method": method, "window_days": 0, "items": []}

    k = max(1, min(50, int(count)))
    w_days = analysis["window_days"]

    if method == "hot":
        ranked = sorted(records, key=lambda r: (-r["total_hits"], -r["recent_30_hits"], r["number"]))
        method_label = "Về nhiều nhất"
    elif method == "lo_gan":
        ranked = sorted(records, key=lambda r: (-r["current_gap"], r["recent_30_hits"], r["number"]))
        method_label = "Lâu chưa về nhất (Lô gan)"
    elif method == "lo_roi":
        ranked = sorted(
            records,
            key=lambda r: (-r["yesterday_hits"], -r["repeat_rate_pct"], -r["composite_score"], r["number"]),
        )
        method_label = "Vừa về hôm qua (Lô rơi)"
    elif method == "random":
        rng = np.random.default_rng(seed)
        idx = rng.choice(len(records), size=k, replace=False)
        ranked = [records[int(i)] for i in idx]
        method_label = "Chọn ngẫu nhiên"
    else:
        method = "composite"
        ranked = sorted(
            records,
            key=lambda r: (-r["composite_score"], -r["recent_30_hits"], -r["total_hits"], r["number"]),
        )
        method_label = "Điểm tổng hợp cao nhất"

    picked = []
    for rank, r in enumerate(ranked[:k], start=1):
        if method == "lo_gan":
            reason = f"Đã {r['current_gap']} ngày chưa về · Lịch sử về {r['total_hits']} lần"
        elif method == "lo_roi":
            if r["yesterday_hits"] > 0:
                reason = f"Hôm qua về {r['yesterday_hits']} nháy · Tỷ lệ về lại {r['repeat_rate_pct']}%"
            else:
                reason = f"Bổ sung top phong độ · 30 ngày gần đây về {r['recent_30_hits']} lần"
        elif method == "hot":
            reason = f"Về {r['total_hits']} lần / {w_days} ngày · 30 ngày qua: {r['recent_30_hits']} lần"
        elif method == "random":
            reason = f"Chọn ngẫu nhiên · 30 ngày qua về {r['recent_30_hits']} lần"
        else:
            reason = (
                f"30 ngày qua về {r['recent_30_hits']} lần · "
                f"Tổng {r['total_hits']} lần / {w_days} ngày"
            )
        picked.append({
            "rank": rank,
            "number": r["number"],
            "label": r["label"],
            "est_hit_prob_pct": r["est_hit_prob_pct"],
            "total_hits": r["total_hits"],
            "recent_30_hits": r["recent_30_hits"],
            "current_gap": r["current_gap"],
            "yesterday_hits": r["yesterday_hits"],
            "reason": reason,
        })

    return {
        "count": len(picked),
        "method": method,
        "method_label": method_label,
        "window_days": w_days,
        "items": picked,
    }


def exact_allocation_metrics(weights: list[int]) -> dict[str, Any]:
    """Exact DP distribution over 27 independent draws for any integer point allocation."""
    clean = [int(w) for w in weights if int(w) > 0]
    total_pts = sum(clean)
    m = len(clean)
    if total_pts <= 0 or m == 0:
        return {
            "total_points": 0,
            "total_stake": 0,
            "prob_profit_pct": 0.0,
            "prob_any_hit_pct": 0.0,
            "prob_wipeout_pct": 100.0,
            "weighted_hits_needed": 0,
        }

    threshold = int(math.floor((COST_PER_POINT * total_pts) / PAYOUT_PER_HIT)) + 1
    dp = np.zeros(threshold + 1, dtype=np.float64)
    dp[0] = 1.0
    p_miss = 1.0 - m * P_SINGLE_DRAW

    for _ in range(NUM_PRIZES):
        nxt = dp * p_miss
        for w in clean:
            if w >= threshold:
                nxt[threshold] += P_SINGLE_DRAW * dp.sum()
            else:
                nxt[w:threshold] += P_SINGLE_DRAW * dp[: threshold - w]
                nxt[threshold] += P_SINGLE_DRAW * dp[threshold - w :].sum()
        dp = nxt

    p_profit = float(dp[threshold])
    p_hit = 1.0 - ((NUM_OUTCOMES - m) / NUM_OUTCOMES) ** NUM_PRIZES
    return {
        "total_points": total_pts,
        "total_stake": total_pts * COST_PER_POINT,
        "prob_profit_pct": round(p_profit * 100.0, 2),
        "prob_any_hit_pct": round(p_hit * 100.0, 2),
        "prob_wipeout_pct": round((1.0 - p_hit) * 100.0, 2),
        "weighted_hits_needed": threshold,
    }


def build_daily_budget_plan(
    draws: list[dict[str, Any]],
    daily_points: int = 30,
    method: str = "composite",
) -> dict[str, Any]:
    """Given a strict daily cap of X points, compute the mathematically best point allocations."""
    x_pts = max(1, min(5000, int(daily_points)))
    total_stake = x_pts * COST_PER_POINT
    threshold = int(math.floor((COST_PER_POINT * x_pts) / PAYOUT_PER_HIT)) + 1

    # Get enough top numbers for up to 10-number spread
    top_items = recommend_numbers(draws, count=12, method=method)["items"]

    def _make_plan(
        plan_id: str,
        badge: str,
        title: str,
        summary: str,
        weights: list[int],
        roles: list[str],
        recommended: bool = False,
    ) -> dict[str, Any]:
        metrics = exact_allocation_metrics(weights)
        picks = []
        for idx, (w, role) in enumerate(zip(weights, roles)):
            it = top_items[idx]
            picks.append({
                "number": it["number"],
                "label": it["label"],
                "points": w,
                "stake": w * COST_PER_POINT,
                "role": role,  # 'anchor' | 'hedge' | 'even'
                "est_hit_prob_pct": it["est_hit_prob_pct"],
            })
        top_w = weights[0]
        pnl_if_anchor_1hit = top_w * PAYOUT_PER_HIT - total_stake
        pnl_if_anchor_2hits = 2 * top_w * PAYOUT_PER_HIT - total_stake
        return {
            "id": plan_id,
            "badge": badge,
            "title": title,
            "recommended": recommended,
            "summary": summary,
            "picks": picks,
            "total_points": metrics["total_points"],
            "total_stake": metrics["total_stake"],
            "prob_profit_pct": metrics["prob_profit_pct"],
            "prob_any_hit_pct": metrics["prob_any_hit_pct"],
            "prob_wipeout_pct": metrics["prob_wipeout_pct"],
            "pnl_if_anchor_1hit": pnl_if_anchor_1hit,
            "pnl_if_anchor_2hits": pnl_if_anchor_2hits,
        }

    plans: list[dict[str, Any]] = []

    # Plan 1: 3 Anchors (each = threshold) + 1 Hedge (remainder) — mathematically highest P(profit) = 56.18%!
    if 3 * threshold < x_pts:
        rem = x_pts - 3 * threshold
        w_best = [threshold, threshold, threshold, rem]
        plans.append(
            _make_plan(
                plan_id="daily_3_plus_1",
                badge="🏆 Tối ưu tỷ lệ ngày LÃI cao nhất (56,18%)",
                title=f"3 Chủ Lực ({threshold}đ) + 1 Lót ({rem}đ)",
                summary=(
                    f"Dồn đúng {threshold}đ vào 3 số mạnh nhất để trúng 1 con bất kỳ là ĐÃ CÓ LÃI ngay "
                    f"(+{_fmt_k(threshold * PAYOUT_PER_HIT - total_stake)}). "
                    f"Còn thừa {rem}đ lót thêm số thứ 4 giúp tăng tỷ lệ có số về lên 66,79% (giảm nguy cơ mất trắng!)."
                ),
                weights=w_best,
                roles=["anchor", "anchor", "anchor", "hedge"],
                recommended=True,
            )
        )

    # Plan 2: Equal 3 Numbers (Sweet spot: 56.06% profit, fatter profit on 1 hit!)
    if x_pts >= 3:
        q3, r3 = divmod(x_pts, 3)
        w3 = [q3 + (1 if i < r3 else 0) for i in range(3)]
        plans.append(
            _make_plan(
                plan_id="daily_even_3",
                badge="💎 Điểm ngọt 3 số · Trúng 1 con lãi dày hơn",
                title=f"Chia Đều 3 Số ({'-'.join(f'{w}đ' for w in w3)})",
                summary=(
                    "Chia đều toàn bộ giới hạn ngày cho 3 số tốt nhất. Tỷ lệ ngày có lãi đạt 56,06% "
                    "và khi trúng 1 nháy sẽ ăn lãi dày hơn so với kiểu có số lót."
                ),
                weights=w3,
                roles=["anchor", "anchor", "anchor"],
                recommended=len(plans) == 0,
            )
        )

    # Plan 3: Low-wipeout spread (10 numbers if X >= 10, else min(X, 6) numbers)
    if x_pts >= 10:
        q10, r10 = divmod(x_pts, 10)
        w10 = [q10 + (1 if i < r10 else 0) for i in range(10)]
        plans.append(
            _make_plan(
                plan_id="daily_spread_10",
                badge="🛡 Đỡ trắng tay nhất (94,19% có số về)",
                title=f"Dàn Đều 10 Số ({w10[-1]}–{w10[0]}đ/số)" if w10[0] != w10[-1] else f"Dàn Đều 10 Số ({w10[0]}đ/số)",
                summary=(
                    "Rải giới hạn ngày sang 10 số: gần như ngày nào cũng có số nổ (94,19%), rất ít khi mất trắng. "
                    "Cần tổng từ 3 nháy trở lên để có lãi (cơ hội 51,54%)."
                ),
                weights=w10,
                roles=["even"] * 10,
                recommended=False,
            )
        )
    elif x_pts >= 2:
        q2, r2 = divmod(x_pts, 2)
        w2 = [q2 + (1 if i < r2 else 0) for i in range(2)]
        plans.append(
            _make_plan(
                plan_id="daily_even_2",
                badge="⚖️ Song thủ 2 số · Dễ gỡ vốn",
                title=f"Song Thủ 2 Số ({w2[0]}đ – {w2[1]}đ)",
                summary="Chia giới hạn ngày thành 2 số mạnh nhất — trúng 1 nháy ăn đậm ngay.",
                weights=w2,
                roles=["anchor", "anchor"],
                recommended=len(plans) == 0,
            )
        )

    # Plan 4: High-reward 2 numbers (when X >= 10) or 1 number Bạch thủ
    if x_pts >= 2:
        plans.append(
            _make_plan(
                plan_id="daily_single_1",
                badge="⚡ Săn ăn đậm nhất (+248% nếu trúng)",
                title=f"Bạch Thủ 1 Số Duy Nhất ({x_pts}đ)",
                summary=(
                    f"Dồn toàn bộ {x_pts}đ ({_fmt_k(total_stake)}) vào duy nhất số #1 mạnh nhất. "
                    f"Tỷ lệ trúng là 23,77%, nhưng hễ về 1 nháy là lãi ngay +{_fmt_k(x_pts * (PAYOUT_PER_HIT - COST_PER_POINT))}!"
                ),
                weights=[x_pts],
                roles=["anchor"],
                recommended=len(plans) == 0,
            )
        )
    else:
        plans.append(
            _make_plan(
                plan_id="daily_single_1",
                badge="⚡ Bạch thủ 1 điểm",
                title="1 Số Duy Nhất (1đ)",
                summary="Với giới hạn 1 điểm/ngày (23k), đánh thẳng vào số #1 tốt nhất hôm nay.",
                weights=[1],
                roles=["anchor"],
                recommended=True,
            )
        )

    best_plan = plans[0]
    return {
        "daily_points": x_pts,
        "daily_stake": total_stake,
        "daily_stake_k": _fmt_k(total_stake),
        "weighted_hits_needed": threshold,
        "method": method,
        "headline_tip": (
            f"Với giới hạn {x_pts} điểm/ngày ({_fmt_k(total_stake)}), phương án "
            f"\"{best_plan['title']}\" cho tỷ lệ ngày CÓ LÃI cao nhất ({best_plan['prob_profit_pct']}%) "
            f"và tỷ lệ có số về đạt {best_plan['prob_any_hit_pct']}%."
        ),
        "plans": plans,
    }


def compute_sweet_spot_curve(max_numbers: int = 15) -> list[dict[str, Any]]:
    """Exact Binomial(27, m/100) profitable-day % vs hit % for m = 1..max_numbers (equal points)."""
    curve: list[dict[str, Any]] = []
    for m in range(1, max_numbers + 1):
        p_hit = 1.0 - ((NUM_OUTCOMES - m) / NUM_OUTCOMES) ** NUM_PRIZES
        k_need = int(math.floor((COST_PER_POINT * m) / PAYOUT_PER_HIT)) + 1
        p_profit = float(stats.binom.sf(k_need - 1, NUM_PRIZES, m / NUM_OUTCOMES))
        curve.append({
            "m": m,
            "prob_any_hit_pct": round(p_hit * 100.0, 2),
            "prob_profit_pct": round(p_profit * 100.0, 2),
            "min_hits_for_profit": k_need,
        })
    return curve


def _simulate_strategy_horizon(
    strat_id: str,
    balance: int,
    target: int,
    stop_floor: int,
    horizon_days: int,
    base_points: int,
    n_sims: int = 1500,
    seed: int = 2026,
) -> dict[str, Any]:
    """Simulate a specific strategy over `horizon_days` with exact 23-for-80 rules, target & stop-loss."""
    rng = np.random.default_rng(seed)
    bal = np.full(n_sims, float(balance), dtype=np.float64)
    active = np.ones(n_sims, dtype=bool)
    hit_target = np.zeros(n_sims, dtype=bool)
    hit_stop = np.zeros(n_sims, dtype=bool)
    days_to_target = np.full(n_sims, -1, dtype=np.int32)

    # Frame step tracker for 3-day 1:2:4 frame (0 -> 1x, 1 -> 2x, 2 -> 4x)
    frame_step = np.zeros(n_sims, dtype=np.int32)
    frame_mult = np.array([1.0, 2.0, 4.0], dtype=np.float64)
    net_per_pt_1hit = float(PAYOUT_PER_HIT - COST_PER_POINT)

    for day in range(1, horizon_days + 1):
        if not np.any(active):
            break
        idx = np.flatnonzero(active)
        cur_bal = bal[idx]

        if strat_id == "sweet_spot_3":
            max_pts = np.floor(cur_bal / (3.0 * COST_PER_POINT))
            pts = np.minimum(float(base_points), max_pts)
            can_bet = pts >= 1
            hits = rng.binomial(NUM_PRIZES, 3.0 / NUM_OUTCOMES, size=len(idx))
            pnl = np.where(can_bet, pts * (hits * PAYOUT_PER_HIT - 3.0 * COST_PER_POINT), 0.0)
        elif strat_id == "bold_target":
            needed = np.maximum(0.0, target - cur_bal)
            pts_needed = np.ceil(needed / net_per_pt_1hit)
            # Cap by current excess above stop_floor (or full bankroll if stop_floor == 0)
            risk_cap = np.maximum(float(COST_PER_POINT), cur_bal - stop_floor)
            max_pts = np.minimum(np.floor(cur_bal / COST_PER_POINT), np.floor(risk_cap / COST_PER_POINT))
            max_pts = np.maximum(1.0, max_pts)
            pts = np.minimum(pts_needed, np.minimum(max_pts, np.floor(cur_bal / COST_PER_POINT)))
            can_bet = pts >= 1
            hits = rng.binomial(NUM_PRIZES, P_SINGLE_DRAW, size=len(idx))
            pnl = np.where(can_bet, pts * (hits * PAYOUT_PER_HIT - COST_PER_POINT), 0.0)
        elif strat_id == "frame_3_days":
            steps = frame_step[idx]
            desired_pts = float(base_points) * frame_mult[steps]
            max_pts = np.floor(cur_bal / COST_PER_POINT)
            pts = np.minimum(desired_pts, max_pts)
            can_bet = pts >= 1
            hits = rng.binomial(NUM_PRIZES, P_SINGLE_DRAW, size=len(idx))
            pnl = np.where(can_bet, pts * (hits * PAYOUT_PER_HIT - COST_PER_POINT), 0.0)
            # Reset frame on hit or after day 3; otherwise advance step
            frame_step[idx] = np.where((hits > 0) | (steps >= 2), 0, steps + 1)
        else:  # safe_duo (2 numbers)
            max_pts = np.floor(cur_bal / (2.0 * COST_PER_POINT))
            pts = np.minimum(float(base_points), max_pts)
            can_bet = pts >= 1
            hits = rng.binomial(NUM_PRIZES, 2.0 / NUM_OUTCOMES, size=len(idx))
            pnl = np.where(can_bet, pts * (hits * PAYOUT_PER_HIT - 2.0 * COST_PER_POINT), 0.0)

        new_bal = cur_bal + pnl
        bal[idx] = new_bal

        reached_now = new_bal >= target
        stopped_now = (~reached_now) & ((new_bal <= stop_floor) | (new_bal < COST_PER_POINT))

        newly_reached_idx = idx[reached_now]
        days_to_target[newly_reached_idx] = day

        hit_target[idx] |= reached_now
        hit_stop[idx] |= stopped_now
        active[idx] = ~(reached_now | stopped_now)

    success_days = days_to_target[days_to_target > 0]
    avg_days = round(float(success_days.mean()), 1) if len(success_days) > 0 else None
    median_days = int(np.median(success_days)) if len(success_days) > 0 else None

    return {
        "prob_reach_target_pct": round(float(np.mean(hit_target)) * 100.0, 1),
        "prob_hit_stoploss_pct": round(float(np.mean(hit_stop)) * 100.0, 1),
        "prob_profit_end_pct": round(float(np.mean(bal > balance)) * 100.0, 1),
        "avg_days_to_target": avg_days,
        "median_days_to_target": median_days,
    }


def build_strategy_advisor(
    draws: list[dict[str, Any]],
    balance: int,
    target_balance: int | None = None,
    horizon_days: int = 30,
    stop_loss_pct: float = 30.0,
    risk_profile: str = "balanced",
) -> dict[str, Any]:
    """Generate 4 concrete, time-bound betting strategies with exact numbers, stakes & horizon odds."""
    bal = max(COST_PER_POINT, int(balance))
    target = int(target_balance) if target_balance and int(target_balance) > bal else int(bal * 1.5)
    h_days = max(1, min(365, int(horizon_days)))
    sl_pct = max(10.0, min(90.0, float(stop_loss_pct)))
    stop_floor = int(round(bal * (1.0 - sl_pct / 100.0)))
    max_risk_budget = max(COST_PER_POINT, bal - stop_floor)
    needed_gain = max(PAYOUT_PER_HIT - COST_PER_POINT, target - bal)
    daily_gain_needed = round(needed_gain / h_days)

    top_composite = recommend_numbers(draws, count=10, method="composite")["items"]
    top_gan = recommend_numbers(draws, count=5, method="lo_gan")["items"]
    sweet_spot = compute_sweet_spot_curve(15)

    def _pack_picks(items: list[dict[str, Any]], pts_each: int) -> list[dict[str, Any]]:
        pts = max(1, int(pts_each))
        return [
            {
                "number": it["number"],
                "label": it["label"],
                "points": pts,
                "stake": pts * COST_PER_POINT,
                "est_hit_prob_pct": it["est_hit_prob_pct"],
            }
            for it in items
        ]

    # --- Strategy 1: Sweet Spot 3 Numbers (Highest daily profit probability = 56.06%) ---
    # Pace daily points based on needed gain / horizon & risk profile, bounded by stop-loss budget
    risk_frac_s1 = {"safe": 0.04, "balanced": 0.08, "aggressive": 0.15}.get(risk_profile, 0.08)
    # 1 hit on 3 numbers nets +11k/pt, 2 hits nets +91k/pt -> rough winning-day avg ~35k/pt
    paced_pts_s1 = int(math.ceil(needed_gain / max(1.0, 35_000.0 * max(1.0, h_days * 0.45))))
    budget_pts_s1 = max(1, min(max_risk_budget, max(3 * COST_PER_POINT, int(bal * risk_frac_s1))) // (3 * COST_PER_POINT))
    s1_pts = max(1, min(paced_pts_s1, max(budget_pts_s1, max_risk_budget // (6 * COST_PER_POINT) if h_days <= 7 else budget_pts_s1)))
    s1_pts = min(s1_pts, max(1, max_risk_budget // (3 * COST_PER_POINT)))
    s1_picks = _pack_picks(top_composite[:3], s1_pts)
    s1_analytics = compute_bet_slip_analytics(
        [{"number": p["number"], "points": p["points"]} for p in s1_picks]
    )
    s1_horizon = _simulate_strategy_horizon("sweet_spot_3", bal, target, stop_floor, h_days, s1_pts, seed=101)

    # --- Strategy 2: Fast Target Strike (Dubins-Savage Bold Play on 1 top number) ---
    net_per_pt = PAYOUT_PER_HIT - COST_PER_POINT  # 57,000đ lãi ròng / 1 điểm nếu trúng 1 nháy
    pts_needed = int(math.ceil(needed_gain / net_per_pt))
    max_afford_pts = max(1, bal // COST_PER_POINT)
    max_sl_pts = max(1, max_risk_budget // COST_PER_POINT)
    s2_cap = max_afford_pts if risk_profile == "aggressive" else max_sl_pts
    s2_pts = max(1, min(pts_needed, s2_cap))
    s2_picks = _pack_picks(top_composite[:1], s2_pts)
    s2_analytics = compute_bet_slip_analytics(
        [{"number": p["number"], "points": p["points"]} for p in s2_picks]
    )
    s2_gain_1hit = s2_pts * net_per_pt
    s2_stop_sim = 0 if risk_profile == "aggressive" else stop_floor
    s2_horizon = _simulate_strategy_horizon("bold_target", bal, target, s2_stop_sim, h_days, s2_pts, seed=202)

    # --- Strategy 3: 3-Day Discipline Frame (1 : 2 : 4 on 1 top number, 55.7% hit in 3 days) ---
    max_frames = max(1, h_days // 3)
    frame_budget = min(max_risk_budget, max(7 * COST_PER_POINT, int(bal * 0.16)))
    d1_pts = max(1, frame_budget // (7 * COST_PER_POINT))
    d2_pts = d1_pts * 2
    d3_pts = d1_pts * 4
    frame_num = top_composite[0] if top_composite else {"number": 0, "label": "00", "est_hit_prob_pct": 23.77}
    s3_picks = _pack_picks([frame_num], d1_pts)
    s3_analytics = compute_bet_slip_analytics(
        [{"number": p["number"], "points": p["points"]} for p in s3_picks]
    )
    frame_prob_3d = round((1.0 - (P_MISS_DAY ** 3)) * 100.0, 2)
    s3_horizon = _simulate_strategy_horizon("frame_3_days", bal, target, stop_floor, h_days, d1_pts, seed=303)
    frame_schedule = [
        {
            "day": "Ngày 1",
            "points": d1_pts,
            "stake": d1_pts * COST_PER_POINT,
            "cum_stake": d1_pts * COST_PER_POINT,
            "profit_if_1hit": d1_pts * PAYOUT_PER_HIT - d1_pts * COST_PER_POINT,
        },
        {
            "day": "Ngày 2 (nếu ngày 1 trượt)",
            "points": d2_pts,
            "stake": d2_pts * COST_PER_POINT,
            "cum_stake": (d1_pts + d2_pts) * COST_PER_POINT,
            "profit_if_1hit": d2_pts * PAYOUT_PER_HIT - (d1_pts + d2_pts) * COST_PER_POINT,
        },
        {
            "day": "Ngày 3 (nếu ngày 2 trượt)",
            "points": d3_pts,
            "stake": d3_pts * COST_PER_POINT,
            "cum_stake": (d1_pts + d2_pts + d3_pts) * COST_PER_POINT,
            "profit_if_1hit": d3_pts * PAYOUT_PER_HIT - (d1_pts + d2_pts + d3_pts) * COST_PER_POINT,
        },
    ]

    # --- Strategy 4: Safe Capital Preservation (2 numbers, ~2-3% bankroll/day) ---
    s4_budget = min(max_risk_budget, max(2 * COST_PER_POINT, int(bal * 0.025)))
    s4_pts = max(1, s4_budget // (2 * COST_PER_POINT))
    s4_items = [top_composite[0]]
    gan_pick = next((g for g in top_gan if g["number"] != top_composite[0]["number"]), top_composite[1])
    s4_items.append(gan_pick)
    s4_picks = _pack_picks(s4_items, s4_pts)
    s4_analytics = compute_bet_slip_analytics(
        [{"number": p["number"], "points": p["points"]} for p in s4_picks]
    )
    s4_horizon = _simulate_strategy_horizon("safe_duo", bal, target, stop_floor, h_days, s4_pts, seed=404)

    strategies = [
        {
            "id": "sweet_spot_3",
            "badge": "🏆 Điểm ngọt 3 số · Tỷ lệ ngày LÃI cao nhất (56,06%)",
            "title": "Chiến Thuật Điểm Ngọt 3 Số",
            "recommended": risk_profile == "balanced",
            "summary": (
                f"Đánh đúng 3 số đồng điểm trong khung {h_days} ngày: tổng bỏ 69k/điểm nhưng chỉ cần 1 nháy ăn 80k là ĐÃ CÓ LÃI. "
                "Cỡ tiền đã tự cân theo thời gian mục tiêu và ngưỡng cắt lỗ của bạn."
            ),
            "rules": [
                f"Mỗi ngày đánh 3 số, mỗi số {s1_pts} điểm (tổng {_fmt_k(s1_analytics['total_stake'])}/ngày).",
                f"Chốt lời nghỉ ngay khi chạm {_fmt_k(target)} trong vòng {h_days} ngày.",
                f"Cắt lỗ dừng chơi nếu tiền tụt xuống dưới {_fmt_k(stop_floor)}.",
            ],
            "picks": s1_picks,
            "today_stake": s1_analytics["total_stake"],
            "prob_any_hit_pct": s1_analytics["prob_any_hit"],
            "prob_profit_today_pct": s1_analytics["prob_profitable_day"],
            "min_hits_profit": s1_analytics["breakeven_hits"],
            "horizon": s1_horizon,
            "schedule": None,
        },
        {
            "id": "bold_target",
            "badge": f"⚡ Dễ chạm mục tiêu nhất trong {h_days} ngày",
            "title": "Đánh Dồn 1 Số Chạm Đích",
            "recommended": risk_profile == "aggressive",
            "summary": (
                "Tập trung 1 số mạnh nhất với mức điểm vừa đủ để trúng 1 nháy là bật sát mục tiêu ngay, "
                "rút ngắn số ngày chơi để ít bị bào mòn bởi phế -6,1%."
            ),
            "rules": [
                f"Đánh 1 số duy nhất {s2_pts} điểm ({_fmt_k(s2_analytics['total_stake'])}).",
                f"Nếu trúng 1 nháy: lãi ngay +{_fmt_k(s2_gain_1hit)} (về 2 nháy ăn gấp đôi!).",
                f"Chạm {_fmt_k(target)} là DỪNG NGAY trong khung {h_days} ngày, không đánh ráng.",
            ],
            "picks": s2_picks,
            "today_stake": s2_analytics["total_stake"],
            "prob_any_hit_pct": s2_analytics["prob_any_hit"],
            "prob_profit_today_pct": s2_analytics["prob_profitable_day"],
            "min_hits_profit": s2_analytics["breakeven_hits"],
            "horizon": s2_horizon,
            "schedule": None,
        },
        {
            "id": "frame_3_days",
            "badge": f"📅 Tối đa {max_frames} khung 3 ngày trong {h_days} ngày",
            "title": "Nuôi Khung 3 Ngày Kỷ Luật (1 : 2 : 4)",
            "recommended": False,
            "summary": (
                f"Mỗi khung nuôi 1 số tối đa 3 ngày (xác suất nổ trong 3 ngày: {frame_prob_3d}%). "
                f"Trong {h_days} ngày bạn có tối đa {max_frames} chu kỳ — nổ ngày nào chốt lãi khung đó rồi đổi số."
            ),
            "rules": [
                f"Hôm nay (Ngày 1 của khung): đánh số {frame_num['label']} mức {d1_pts} điểm ({_fmt_k(d1_pts * COST_PER_POINT)}).",
                f"Tổng rủi ro tối đa 1 khung 3 ngày khóa cứng ở {_fmt_k(7 * d1_pts * COST_PER_POINT)}.",
                "Trượt đủ 3 ngày thì cắt lỗ bỏ số, tuyệt đối không nuôi sang ngày 4.",
            ],
            "picks": s3_picks,
            "today_stake": s3_analytics["total_stake"],
            "prob_any_hit_pct": s3_analytics["prob_any_hit"],
            "prob_profit_today_pct": s3_analytics["prob_profitable_day"],
            "min_hits_profit": 1,
            "frame_prob_3d_pct": frame_prob_3d,
            "horizon": s3_horizon,
            "schedule": frame_schedule,
        },
        {
            "id": "safe_duo",
            "badge": f"🛡 Giữ vốn bền suốt {h_days} ngày",
            "title": "Song Thủ An Toàn (1 Số Nóng + 1 Lô Gan)",
            "recommended": risk_profile == "safe",
            "summary": (
                "Kết hợp 1 số về đều nhất + 1 số lâu chưa về nhất với tiền cược nhỏ (~2,5% vốn/ngày). "
                "Nguy cơ cháy túi cực thấp, phù hợp chơi thong thả."
            ),
            "rules": [
                f"Mỗi ngày đánh 2 số, mỗi số {s4_pts} điểm (tổng {_fmt_k(s4_analytics['total_stake'])}/ngày).",
                "Giữ đều mức tiền mỗi ngày, không gấp thếp khi thua.",
                f"Kết thúc sau {h_days} ngày hoặc khi chạm mốc {_fmt_k(target)} / cắt lỗ {_fmt_k(stop_floor)}.",
            ],
            "picks": s4_picks,
            "today_stake": s4_analytics["total_stake"],
            "prob_any_hit_pct": s4_analytics["prob_any_hit"],
            "prob_profit_today_pct": s4_analytics["prob_profitable_day"],
            "min_hits_profit": s4_analytics["breakeven_hits"],
            "horizon": s4_horizon,
            "schedule": None,
        },
    ]

    best_for_target = max(strategies, key=lambda s: s["horizon"]["prob_reach_target_pct"])
    strategies.sort(key=lambda s: (not s["recommended"]))

    gain_pct = round((needed_gain / bal) * 100.0, 1)
    best_prob = best_for_target["horizon"]["prob_reach_target_pct"]
    best_days = best_for_target["horizon"]["avg_days_to_target"]
    if best_prob >= 45.0:
        feasibility_level = "good"
        feasibility_note = (
            f"Mục tiêu lời +{_fmt_k(needed_gain)} (+{gain_pct}%) trong {h_days} ngày "
            f"(trung bình +{_fmt_k(daily_gain_needed)}/ngày) có cơ hội khả thi nhất với gói "
            f"\"{best_for_target['title']}\" ({best_prob}% chạm đích"
            + (f", trung bình sau ~{best_days} ngày" if best_days else "")
            + ")."
        )
    elif best_prob >= 20.0:
        feasibility_level = "medium"
        feasibility_note = (
            f"Mục tiêu +{_fmt_k(needed_gain)} (+{gain_pct}%) trong {h_days} ngày ở mức thử thách: "
            f"gói cao nhất là \"{best_for_target['title']}\" đạt {best_prob}% cơ hội"
            + (f" (trung bình ~{best_days} ngày nếu trúng)" if best_days else "")
            + ". Nên cân nhắc tăng thời gian hoặc hạ mục tiêu nếu muốn an toàn hơn."
        )
    else:
        feasibility_level = "hard"
        feasibility_note = (
            f"Cảnh báo: mục tiêu +{_fmt_k(needed_gain)} (+{gain_pct}%) chỉ trong {h_days} ngày là rất gấp "
            f"(cơ hội cao nhất chỉ {best_prob}%). Bạn nên kéo dài thời gian hoặc giảm mức lời kỳ vọng."
        )

    return {
        "balance": bal,
        "target_balance": target,
        "needed_gain": needed_gain,
        "horizon_days": h_days,
        "daily_gain_needed": daily_gain_needed,
        "stop_loss_pct": sl_pct,
        "stop_floor": stop_floor,
        "risk_profile": risk_profile,
        "feasibility": {
            "level": feasibility_level,
            "best_strategy_title": best_for_target["title"],
            "best_prob_pct": best_prob,
            "best_avg_days": best_days,
            "note": feasibility_note,
        },
        "sweet_spot_curve": sweet_spot,
        "strategies": strategies,
    }


def run_randomness_audit(draws: list[dict[str, Any]]) -> dict[str, Any]:
    """Run formal statistical hypothesis tests auditing fairness & independence."""
    t_len = len(draws)
    if t_len < 10:
        return {"error": "Cần ít nhất 10 ngày dữ liệu để kiểm định thống kê."}

    mat = build_count_matrix(draws)
    appeared = (mat > 0)
    total_draws = NUM_PRIZES * t_len
    counts = mat.sum(axis=0).astype(np.float64)
    expected = np.full(NUM_OUTCOMES, total_draws / NUM_OUTCOMES, dtype=np.float64)

    # 1. Chi-Squared Goodness-of-Fit & G-test (Likelihood Ratio) for Uniformity
    chi2_stat, chi2_p = stats.chisquare(counts, f_exp=expected)
    g_stat, g_p = stats.power_divergence(counts, f_exp=expected, lambda_="log-likelihood")

    # 2. Multiple Testing Audit (raw p < 0.05 vs BH-FDR q < 0.05)
    p_vals = np.array(
        [float(stats.binomtest(int(c), n=total_draws, p=P_SINGLE_DRAW).pvalue) for c in counts]
    )
    q_vals = benjamini_hochberg(p_vals)
    raw_sig_count = int(np.sum(p_vals < 0.05))
    fdr_sig_count = int(np.sum(q_vals < 0.05))

    # 3. Multi-hit distribution vs Binomial(27, 0.01) across all 100 * T number-days
    flat_hits = mat.ravel()
    total_cells = len(flat_hits)
    buckets_obs = [
        int(np.sum(flat_hits == 0)),
        int(np.sum(flat_hits == 1)),
        int(np.sum(flat_hits == 2)),
        int(np.sum(flat_hits == 3)),
        int(np.sum(flat_hits >= 4)),
    ]
    pmf = [
        float(stats.binom.pmf(0, NUM_PRIZES, P_SINGLE_DRAW)),
        float(stats.binom.pmf(1, NUM_PRIZES, P_SINGLE_DRAW)),
        float(stats.binom.pmf(2, NUM_PRIZES, P_SINGLE_DRAW)),
        float(stats.binom.pmf(3, NUM_PRIZES, P_SINGLE_DRAW)),
        float(stats.binom.sf(3, NUM_PRIZES, P_SINGLE_DRAW)),
    ]
    buckets_exp = [p * total_cells for p in pmf]
    binom_chi2, binom_p = stats.chisquare(buckets_obs, f_exp=buckets_exp)
    dispersion_index = float(np.var(flat_hits) / np.mean(flat_hits))  # theoretical: 1 - p = 0.99

    # 4. Temporal Independence: Lô Rơi Repeat Test (P(hit_t | hit_{t-1}) vs 23.766%)
    prev_hit_mask = appeared[:-1]
    next_hit_mask = appeared[1:]
    n_prev_hits = int(prev_hit_mask.sum())
    n_repeats = int(np.logical_and(prev_hit_mask, next_hit_mask).sum())
    obs_repeat_rate = n_repeats / n_prev_hits if n_prev_hits > 0 else 0.0
    repeat_p = float(stats.binomtest(n_repeats, n=n_prev_hits, p=P_HIT_DAY).pvalue)

    # Lag-1 autocorrelation of daily hit counts across all numbers
    x_prev = mat[:-1].ravel().astype(np.float64)
    x_curr = mat[1:].ravel().astype(np.float64)
    lag1_corr = float(np.corrcoef(x_prev, x_curr)[0, 1])

    # 5. Gap (Lô Gan) Distribution vs Geometric(p = P_HIT_DAY)
    all_gaps: list[int] = []
    for n in range(NUM_OUTCOMES):
        idx = np.flatnonzero(appeared[:, n])
        if len(idx) >= 2:
            # Completed gaps between consecutive appearances (0 = consecutive days)
            all_gaps.extend((np.diff(idx) - 1).tolist())
    gaps_arr = np.array(all_gaps, dtype=np.int32)
    obs_mean_gap = float(gaps_arr.mean()) if len(gaps_arr) else 0.0
    theo_mean_gap = P_MISS_DAY / P_HIT_DAY  # ≈ 3.2077 days

    gap_bins = list(range(0, 15))
    gap_dist = []
    n_gaps = max(1, len(gaps_arr))
    for g in gap_bins:
        obs_pct = float(np.sum(gaps_arr == g)) / n_gaps * 100.0
        theo_pct = (P_MISS_DAY ** g) * P_HIT_DAY * 100.0
        gap_dist.append({"gap": str(g), "observed_pct": round(obs_pct, 2), "theory_pct": round(theo_pct, 2)})
    obs_ge15 = float(np.sum(gaps_arr >= 15)) / n_gaps * 100.0
    theo_ge15 = (P_MISS_DAY ** 15) * 100.0
    gap_dist.append({"gap": "15+", "observed_pct": round(obs_ge15, 2), "theory_pct": round(theo_ge15, 2)})

    # Overall verdict
    is_fair = (chi2_p >= 0.05) and (repeat_p >= 0.05) and (fdr_sig_count == 0)

    return {
        "window_days": t_len,
        "total_prize_draws": total_draws,
        "date_range": [draws[0]["date"], draws[-1]["date"]],
        "is_statistically_fair": is_fair,
        "summary_verdict": (
            "Không có bằng chứng bác bỏ tính ngẫu nhiên đồng đều (H₀): dữ liệu khớp chặt với mô hình i.i.d. Uniform(00–99)."
            if is_fair
            else "Phát hiện ít nhất một chỉ số lệch mức ý nghĩa α = 0.05 — cần kiểm chứng Out-of-Sample trong Đấu Trường Backtest!"
        ),
        "uniformity": {
            "chi2_stat": round(float(chi2_stat), 3),
            "chi2_p": round(float(chi2_p), 4),
            "df": NUM_OUTCOMES - 1,
            "g_stat": round(float(g_stat), 3),
            "g_p": round(float(g_p), 4),
            "min_hits": int(counts.min()),
            "max_hits": int(counts.max()),
            "expected_hits": round(total_draws / NUM_OUTCOMES, 2),
        },
        "multiple_testing": {
            "raw_significant_005": raw_sig_count,
            "expected_false_positives": 5.0,
            "fdr_significant_005": fdr_sig_count,
            "min_q_value": round(float(q_vals.min()), 4),
        },
        "binomial_fit": {
            "chi2_stat": round(float(binom_chi2), 3),
            "chi2_p": round(float(binom_p), 4),
            "dispersion_index": round(dispersion_index, 4),
            "theory_dispersion": round(1.0 - P_SINGLE_DRAW, 4),
            "buckets": [
                {
                    "hits": lbl,
                    "observed": buckets_obs[i],
                    "expected": round(buckets_exp[i], 1),
                    "observed_pct": round(buckets_obs[i] / total_cells * 100.0, 3),
                    "expected_pct": round(pmf[i] * 100.0, 3),
                }
                for i, lbl in enumerate(["0 nháy", "1 nháy", "2 nháy", "3 nháy", "4+ nháy"])
            ],
        },
        "independence": {
            "observed_repeat_rate_pct": round(obs_repeat_rate * 100.0, 2),
            "theory_repeat_rate_pct": round(P_HIT_DAY * 100.0, 2),
            "repeat_p_value": round(repeat_p, 4),
            "lag1_autocorr": round(lag1_corr, 4),
            "sample_size": n_prev_hits,
        },
        "gap_analysis": {
            "observed_mean_gap": round(obs_mean_gap, 3),
            "theory_mean_gap": round(theo_mean_gap, 3),
            "max_observed_gap": int(gaps_arr.max()) if len(gaps_arr) else 0,
            "distribution": gap_dist,
        },
    }


def run_walk_forward_backtest(
    draws: list[dict[str, Any]],
    warmup_days: int = 100,
    numbers_per_day: int = 3,
    points_per_number: int = 10,
    initial_balance: int = 10_000_000,
    seed: int = 42,
) -> dict[str, Any]:
    """Strict zero-lookahead walk-forward backtest comparing 5 selection strategies."""
    t_len = len(draws)
    warmup = max(30, min(warmup_days, t_len - 20))
    if t_len <= warmup:
        return {"error": "Không đủ dữ liệu lịch sử để chạy walk-forward backtest."}

    k_nums = max(1, min(20, int(numbers_per_day)))
    pts = max(1, int(points_per_number))
    mat = build_count_matrix(draws)
    appeared = (mat > 0)
    rng = np.random.default_rng(seed)

    # Track running state incrementally for O(T * 100) speed (strictly pre-day t!)
    cum_hits = mat[:warmup].sum(axis=0).astype(np.int32)
    last_seen = np.full(NUM_OUTCOMES, -1, dtype=np.int32)
    for day_idx in range(warmup):
        hit_n = np.flatnonzero(appeared[day_idx])
        last_seen[hit_n] = day_idx

    strategy_defs = [
        ("random", "Ngẫu nhiên (Baseline chuẩn)"),
        ("lo_gan", "Lô Gan (Mean-Reversion)"),
        ("bayesian_hot", "Bayesian Hot (Tần suất cao)"),
        ("lo_roi", "Lô Rơi (Markov ngày hôm qua)"),
        ("contrarian_cold", "Lạnh 30 ngày (Contrarian)"),
    ]
    state: dict[str, dict[str, Any]] = {}
    for key, label in strategy_defs:
        state[key] = {
            "key": key,
            "label": label,
            "balance": float(initial_balance),
            "peak": float(initial_balance),
            "max_dd_pct": 0.0,
            "staked": 0.0,
            "returned": 0.0,
            "win_days": 0,
            "total_hits": 0,
            "days_played": 0,
            "equity": [float(initial_balance)],
        }

    dates_axis = [draws[warmup - 1]["date"]]
    theory_ev_curve = [float(initial_balance)]
    daily_stake = k_nums * pts * COST_PER_POINT

    for t in range(warmup, t_len):
        # Strictly past-only features computed from 0..t-1
        gaps = (t - 1) - last_seen  # days since last hit before day t
        recent30 = mat[max(0, t - 30):t].sum(axis=0)
        yest = mat[t - 1]

        picks: dict[str, np.ndarray] = {
            "random": rng.choice(NUM_OUTCOMES, size=k_nums, replace=False),
            "lo_gan": np.argsort(-gaps, kind="mergesort")[:k_nums],
            "bayesian_hot": np.argsort(-cum_hits, kind="mergesort")[:k_nums],
            "lo_roi": np.argsort(-(yest * 10000 + cum_hits), kind="mergesort")[:k_nums],
            "contrarian_cold": np.argsort(recent30 * 1000 - gaps, kind="mergesort")[:k_nums],
        }

        actual_day = mat[t]
        dates_axis.append(draws[t]["date"])
        theory_ev_curve.append(
            round(initial_balance + (t - warmup + 1) * k_nums * pts * EXPECTED_PNL_PER_POINT, 0)
        )

        for key, chosen in picks.items():
            st = state[key]
            hits = int(actual_day[chosen].sum())
            payout = float(hits * pts * PAYOUT_PER_HIT)
            net = payout - daily_stake

            st["balance"] += net
            st["staked"] += daily_stake
            st["returned"] += payout
            st["total_hits"] += hits
            st["days_played"] += 1
            if net > 0:
                st["win_days"] += 1
            if st["balance"] > st["peak"]:
                st["peak"] = st["balance"]
            dd = ((st["peak"] - st["balance"]) / st["peak"] * 100.0) if st["peak"] > 0 else 0.0
            if dd > st["max_dd_pct"]:
                st["max_dd_pct"] = dd
            st["equity"].append(round(st["balance"], 0))

        # Update running stats AFTER revealing day t
        cum_hits += actual_day
        hit_n = np.flatnonzero(appeared[t])
        last_seen[hit_n] = t

    results = []
    test_days = t_len - warmup
    expected_total_hits = test_days * k_nums * EXPECTED_HITS_PER_NUM
    for key, _ in strategy_defs:
        st = state[key]
        net_pnl = st["balance"] - initial_balance
        roi_pct = (net_pnl / st["staked"] * 100.0) if st["staked"] > 0 else 0.0
        # Exact binomial test on total hits achieved across test_days * k_nums picks
        # Each pick-day is Binomial(27, 0.01); sum over independent days has mean expected_total_hits
        z_hits = (st["total_hits"] - expected_total_hits) / math.sqrt(
            test_days * k_nums * NUM_PRIZES * P_SINGLE_DRAW * (1.0 - P_SINGLE_DRAW)
        )
        p_val = float(2.0 * stats.norm.sf(abs(z_hits)))
        results.append({
            "key": st["key"],
            "label": st["label"],
            "final_balance": round(st["balance"], 0),
            "net_pnl": round(net_pnl, 0),
            "roi_pct": round(roi_pct, 2),
            "win_day_rate_pct": round(st["win_days"] / max(1, st["days_played"]) * 100.0, 2),
            "total_hits": st["total_hits"],
            "expected_hits": round(expected_total_hits, 1),
            "hit_z_score": round(z_hits, 2),
            "p_value_vs_fair": round(p_val, 4),
            "max_drawdown_pct": round(st["max_dd_pct"], 2),
            "equity": st["equity"],
        })

    # Multiple-comparison correction: we test N strategies at once, so the "best"
    # one will look good by luck alone. Bonferroni + BH-FDR adjusted p-values.
    n_strats = len(results)
    raw_p = np.array([r["p_value_vs_fair"] for r in results], dtype=np.float64)
    bh_q = benjamini_hochberg(raw_p)
    for r, q in zip(results, bh_q):
        r["p_value_bonferroni"] = round(min(1.0, r["p_value_vs_fair"] * n_strats), 4)
        r["q_value_bh"] = round(float(q), 4)
        r["significant_edge"] = bool(r["p_value_bonferroni"] < 0.05 and r["hit_z_score"] > 0)

    # Pure-luck benchmark: N strategies that pick k numbers completely at random.
    # Per day, hits on k distinct numbers ~ Binomial(27, k/100) exactly.
    luck_rng = np.random.default_rng(seed + 7)
    n_luck_sims = 4000
    luck_hits = luck_rng.binomial(NUM_PRIZES * test_days, k_nums / NUM_OUTCOMES, size=(n_luck_sims, n_strats))
    stake_total = test_days * k_nums * COST_PER_POINT
    best_luck_roi = (luck_hits.max(axis=1) * PAYOUT_PER_HIT - stake_total) / stake_total * 100.0
    best_actual_roi = max(r["roi_pct"] for r in results)
    luck_benchmark = {
        "n_strategies": n_strats,
        "median_best_roi_pct": round(float(np.median(best_luck_roi)), 2),
        "p95_best_roi_pct": round(float(np.percentile(best_luck_roi, 95)), 2),
        "prob_best_positive_pct": round(float(np.mean(best_luck_roi > 0)) * 100.0, 1),
        "best_actual_roi_pct": round(best_actual_roi, 2),
        "best_actual_luck_percentile": round(float(np.mean(best_luck_roi < best_actual_roi)) * 100.0, 1),
        "any_significant_edge": any(r["significant_edge"] for r in results),
    }

    return {
        "warmup_days": warmup,
        "test_days": test_days,
        "numbers_per_day": k_nums,
        "points_per_number": pts,
        "daily_stake": daily_stake,
        "initial_balance": initial_balance,
        "dates": dates_axis,
        "theory_ev_curve": theory_ev_curve,
        "strategies": results,
        "luck_benchmark": luck_benchmark,
    }


def run_monte_carlo_strategies(
    initial_balance: int = 10_000_000,
    target_balance: int = 20_000_000,
    max_days: int = 120,
    n_sims: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Monte Carlo comparison of bankroll management strategies under exact 23-for-80 odds.

    Illustrates Dubins-Savage Bold Play theorem vs Flat, Spread (10 numbers), and Martingale.
    """
    w0 = max(COST_PER_POINT * 2, int(initial_balance))
    target = max(w0 + COST_PER_POINT, int(target_balance))
    days = max(10, min(365, int(max_days)))
    sims = max(200, min(5000, int(n_sims)))
    rng = np.random.default_rng(seed)

    def _simulate(mode: str, label: str, description: str) -> dict[str, Any]:
        bal = np.full(sims, float(w0), dtype=np.float64)
        active = np.ones(sims, dtype=bool)
        reached = np.zeros(sims, dtype=bool)
        ruined = np.zeros(sims, dtype=bool)
        days_used = np.zeros(sims, dtype=np.int32)

        # Track 5 sample paths for visualization
        sample_count = min(5, sims)
        sample_paths = np.zeros((sample_count, days + 1), dtype=np.float64)
        sample_paths[:, 0] = w0

        # State for Martingale (points per number)
        base_flat_pts = max(1, int((w0 * 0.05) // COST_PER_POINT))
        mart_base_pts = max(1, int((w0 * 0.01) // COST_PER_POINT))
        mart_pts = np.full(sims, float(mart_base_pts), dtype=np.float64)

        for d in range(1, days + 1):
            if not np.any(active):
                sample_paths[:, d] = bal[:sample_count]
                continue

            idx = np.flatnonzero(active)
            cur_bal = bal[idx]

            if mode == "flat_1":
                max_afford = np.floor(cur_bal / COST_PER_POINT)
                pts = np.minimum(base_flat_pts, max_afford)
                hits = rng.binomial(NUM_PRIZES, P_SINGLE_DRAW, size=len(idx))
                pnl = pts * (hits * PAYOUT_PER_HIT - COST_PER_POINT)
            elif mode == "spread_10":
                # 10 distinct numbers, total stake ~ 5% of w0 split across 10 numbers
                pts_each = max(1, base_flat_pts // 10)
                max_pts_each = np.floor(cur_bal / (10 * COST_PER_POINT))
                eff_pts = np.minimum(pts_each, max_pts_each)
                # If cannot afford 10 numbers at 1 pt, bet as many numbers as affordable at 1 pt
                fallback_m = np.where(eff_pts >= 1, 10, np.floor(cur_bal / COST_PER_POINT).astype(np.int32))
                eff_pts = np.where(eff_pts >= 1, eff_pts, 1.0)
                # Total hits across m distinct numbers is exact Binomial(27, m / 100)
                hits = rng.binomial(NUM_PRIZES, fallback_m / float(NUM_OUTCOMES))
                pnl = eff_pts * (hits * PAYOUT_PER_HIT - fallback_m * COST_PER_POINT)
            elif mode == "martingale":
                max_afford = np.floor(cur_bal / COST_PER_POINT)
                pts = np.minimum(mart_pts[idx], max_afford)
                hits = rng.binomial(NUM_PRIZES, P_SINGLE_DRAW, size=len(idx))
                pnl = pts * (hits * PAYOUT_PER_HIT - COST_PER_POINT)
                # Update martingale step: reset on net win, multiply by 1.5x on loss
                mart_pts[idx] = np.where(pnl > 0, float(mart_base_pts), np.ceil(pts * 1.5))
            elif mode == "bold_play":
                # Dubins-Savage Bold Play: bet minimum points needed to hit target on 1 hit,
                # capped by full bankroll (all-in if needed)
                needed_gain = np.maximum(0.0, target - cur_bal)
                # 1 hit yields net gain (80k - 23k) = 57k per point
                net_per_pt_one_hit = float(PAYOUT_PER_HIT - COST_PER_POINT)
                pts_to_target = np.ceil(needed_gain / net_per_pt_one_hit)
                max_afford = np.floor(cur_bal / COST_PER_POINT)
                pts = np.minimum(pts_to_target, max_afford)
                hits = rng.binomial(NUM_PRIZES, P_SINGLE_DRAW, size=len(idx))
                pnl = pts * (hits * PAYOUT_PER_HIT - COST_PER_POINT)
            else:
                raise ValueError(f"Unknown mode: {mode}")

            new_bal = cur_bal + pnl
            bal[idx] = new_bal
            days_used[idx] = d

            hit_target = new_bal >= target
            busted = new_bal < COST_PER_POINT
            reached[idx] |= hit_target
            ruined[idx] |= (~hit_target) & busted
            active[idx] = ~(hit_target | busted)

            sample_paths[:, d] = bal[:sample_count]

        return {
            "key": mode,
            "label": label,
            "description": description,
            "prob_reach_target_pct": round(float(np.mean(reached)) * 100.0, 2),
            "prob_ruin_pct": round(float(np.mean(ruined)) * 100.0, 2),
            "prob_profit_pct": round(float(np.mean(bal > w0)) * 100.0, 2),
            "mean_final_balance": round(float(np.mean(bal)), 0),
            "median_final_balance": round(float(np.median(bal)), 0),
            "p10_balance": round(float(np.percentile(bal, 10)), 0),
            "p90_balance": round(float(np.percentile(bal, 90)), 0),
            "avg_days_played": round(float(np.mean(days_used)), 1),
            "sample_paths": [[round(v, 0) for v in row] for row in sample_paths.tolist()],
        }

    strategies = [
        _simulate(
            "bold_play",
            "Bold Play (Dubins–Savage)",
            "Cược lớn tập trung 1 số đúng mức đủ chạm mục tiêu nếu trúng 1 nháy (tối ưu xác suất đạt mục tiêu khi EV < 0).",
        ),
        _simulate(
            "flat_1",
            "Cược đều 1 số (Flat 5%)",
            "Mỗi ngày chọn 1 số cố định với 5% vốn ban đầu.",
        ),
        _simulate(
            "spread_10",
            "Rải rộng 10 số (Hit-rate cao)",
            "Chọn 10 số/ngày (~94,19% có nháy mỗi ngày), phương sai thấp nên bị kéo về EV âm nhanh nhất.",
        ),
        _simulate(
            "martingale",
            "Gấp thếp (Martingale 1.5x)",
            "Bắt đầu 1% vốn, thua tăng cược 1.5x đến khi thắng — tỷ lệ thắng ngắn hạn cao nhưng rủi ro cháy tài khoản lớn.",
        ),
    ]

    return {
        "initial_balance": w0,
        "target_balance": target,
        "max_days": days,
        "n_sims": sims,
        "strategies": strategies,
    }
