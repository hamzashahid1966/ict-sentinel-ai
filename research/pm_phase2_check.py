import sys, math, numpy as np
sys.path.insert(0, "research")
import pm_phase2 as P
book = [r for r in P.load_book() if 0.02 < r["mid"] < 0.98]
book.sort(key=lambda r: r["s"])
feats = ["prev", "prev_move", "mom10", "vel", "sigma_x", "streak", "hour"]
y = np.array([1.0 if r["win"] == "UP" else 0.0 for r in book])
X = P.design(book, feats)
names = ["mkt_logodds"] + feats[:-1] + ["hour_sin", "hour_cos"]
h = len(book) // 2
for label, tr, te in (("fit 1st half -> test 2nd", slice(0, h), slice(h, None)),
                      ("fit 2nd half -> test 1st", slice(h, None), slice(0, h))):
    mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-9
    mu[0], sd[0] = 0, 1
    Z = np.c_[np.ones(len(X)), (X - mu) / sd]
    w = P.fit_logistic(Z[tr], y[tr])
    pm = 1 / (1 + np.exp(-Z @ w))
    base = np.array([r["mid"] for r in book])
    print(label, "log loss model %.4f vs market %.4f" % (P.scores(pm[te], y[te])[1], P.scores(base[te], y[te])[1]))
    print("   coefficients:", ", ".join(f"{n} {c:+.2f}" for n, c in zip(names, w[1:])))
    bets = []
    for r, q in zip([book[i] for i in range(len(book))][te], pm[te]):
        for side, prob in (("UP", q), ("DOWN", 1 - q)):
            px = r["ask"][side]
            if 0.03 <= px <= 0.97 and prob - px >= 0.03:
                n = P.STAKE / px
                bets.append(n * (r["win"] == side) - P.STAKE - P.fee(px, n))
    bets = np.array(bets)
    print("   bets %d: %+.2f$ per bet (95%% %+.2f to %+.2f), total %+.1f$" % ((len(bets), bets.mean()) + P.ci(bets) + (bets.sum(),)))
# mom10 alone, both directions, simple rule: does the market under-react to the first 10 s?
for lab, sl in (("1st half", slice(0, h)), ("2nd half", slice(h, None))):
    rs = book[sl]
    big = [r for r in rs if abs(r["f"]["mom10"]) >= np.percentile([abs(x["f"]["mom10"]) for x in book], 67)]
    v = []
    for r in big:
        side = "UP" if r["f"]["mom10"] > 0 else "DOWN"
        px = r["ask"][side]
        if 0.03 <= px <= 0.97:
            n = P.STAKE / px
            v.append(n * (r["win"] == side) - P.STAKE - P.fee(px, n))
    v = np.array(v)
    print(f"buy the side of a big first-10 s BTC move (top third), {lab}: {len(v)} trades {v.mean():+.2f}$ (95% {P.ci(v)[0]:+.2f} to {P.ci(v)[1]:+.2f})")
