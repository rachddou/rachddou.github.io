"""Given functions for TP4. Nothing to complete here: your work goes in the notebook.

From the notebook, show_source(break_map) prints one function and show_source() prints the whole file.
"""
import inspect
import os
import shutil
import sys
import time
import urllib.request
import warnings
import zipfile

import matplotlib.pyplot as plt
import numpy as np
import torch
import torch.nn.functional as F

__version__ = "2026.8"

_data_url = None          # course website, set by setup(); "_" so that `from tp4_utils import *` does not overwrite
                          # the DATA_URL of the notebook
CLASS_COLORS = ["#8C564B", "#E07B39", "#1F77B4", "#E8B33A", "#D62728", "#9467BD", "#7F7F7F", "#2CA02C", "#7FBF5F"]


# ---------- Setup and files ----------

def setup(data_url):
    """Prepare the plots, fix the random seeds and return the device: 'cuda' (GPU, e.g. a T4 on Kaggle or Colab) if
    there is one, else 'mps' (Apple GPU), else 'cpu' (part 1 is fine on a CPU; the two trainings of part 2 are slower)."""
    global _data_url
    _data_url = data_url
    plt.rcParams["figure.dpi"] = 100
    torch.manual_seed(0)
    np.random.seed(0)
    if torch.cuda.is_available():
        print("GPU found:", torch.cuda.get_device_name(0))
        return "cuda"
    if torch.backends.mps.is_available():
        print("Apple GPU found (mps)")
        return "mps"
    print("No GPU: everything runs on the CPU (the two trainings of part 2 take several minutes each).")
    return "cpu"


def download(name):
    """Path of the file `name`: already here, or downloaded from the course website."""
    if os.path.exists(name):
        return name
    source = _data_url + name
    try:
        with urllib.request.urlopen(source, timeout=300) as response, open(name + ".part", "wb") as f:
            shutil.copyfileobj(response, f)
        if name.endswith(".npz") and not zipfile.is_zipfile(name + ".part"):
            raise ValueError("this is not an .npz file")
        os.replace(name + ".part", name)
        return name
    except Exception as error:
        raise FileNotFoundError(f"could not download {source} ({error}): check the internet access "
                                "(Kaggle: Settings -> Internet -> On)") from None


def show_source(function=None):
    """Print the code of a function of this file, or of the whole file."""
    from IPython.display import Code, display
    if function is None:
        function = sys.modules[__name__]
    display(Code(inspect.getsource(function), language="python"))


# ---------- Part 1: data ----------

def load_ndvi():
    """NDVI of the two windows of the site, every Sentinel-2 acquisition of 2017-2024 with a clear pixel:
    forest, fields (T, H, W) float32 with NaN where the pixel is not clear; forest_clear, fields_clear (T, H, W) bool;
    t (T,) decimal year; date (T,) YYYYMMDD; forest_pixel, cut_pixel: (row, column) in the forest window."""
    with np.load(download("tp4_der_ndvi.npz")) as f:
        data = {"t": f["t"], "date": f["date"], "forest_pixel": tuple(int(v) for v in f["forest_pixel"]),
                "cut_pixel": tuple(int(v) for v in f["cut_pixel"])}
        for window in ["forest", "fields"]:
            raw = f[window]
            data[window + "_clear"] = raw != -32768
            data[window] = np.where(data[window + "_clear"], raw / 10000, np.nan).astype(np.float32)
    return data


def date_text(date):
    """20190411 -> '11 Apr 2019'."""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    date = int(date)
    return f"{date % 100} {months[date // 100 % 100 - 1]} {date // 10000}"


# ---------- Part 1: maps (vectorised over the pixels) ----------

def _wls_pixels(X, y, weights, min_dates):
    """Weighted least squares in every pixel at once: X (T, K), y and weights (T, P). Returns beta (P, K), NaN where
    a pixel has fewer than min_dates dates of weight 1."""
    y0 = np.where(weights > 0, y, 0.0)
    A = np.einsum("tp,ti,tj->pij", weights, X, X)
    b = np.einsum("tp,ti,tp->pi", weights, X, y0)
    ok = weights.sum(0) >= min_dates
    beta = np.full((y.shape[1], X.shape[1]), np.nan)
    beta[ok] = np.linalg.solve(A[ok], b[ok][..., None])[..., 0]
    return beta


def fit_maps(ndvi, clear, t, design):
    """The model trend + one harmonic, fitted by weighted least squares in every pixel of a window (T, H, W), with
    your `design`. Maps (H, W): mean (NDVI at t0), trend (NDVI per year), amplitude, peak (day of the year).
    NaN where a pixel has fewer than 8 clear dates."""
    T, H, W = ndvi.shape
    X = design(t, 1, True)
    beta = _wls_pixels(X, ndvi.reshape(T, -1).astype(float), clear.reshape(T, -1).astype(float), 8)
    a, b, c, d = beta.T
    return {"mean": a.reshape(H, W), "trend": b.reshape(H, W), "amplitude": np.hypot(c, d).reshape(H, W),
            "peak": ((np.arctan2(d, c) / (2 * np.pi)) % 1 * 365.25 + 1).reshape(H, W)}


def break_map(ndvi, clear, t, design, k=3, m=6, harmonics=2, history_end=2019.0, floor=0.05):
    """The break test of each pixel of a window (T, H, W), the same rule as your `break_test` but for all the pixels
    at once: decimal year of the break (H, W), NaN where there is none (or fewer than 10 clear dates before
    history_end)."""
    T, H, W = ndvi.shape
    y = ndvi.reshape(T, -1).astype(float)
    c = clear.reshape(T, -1)
    X = design(t, harmonics, False)
    history = c & (t < history_end)[:, None]
    beta = _wls_pixels(X, y, history.astype(float), 10)
    residual = y - X @ beta.T
    n = np.maximum(history.sum(0), 1)
    sigma = np.maximum(floor, np.sqrt((np.where(history, residual, 0.0) ** 2).sum(0) / n))
    flags = c & (np.abs(np.where(c, residual, 0.0)) > k * sigma)
    run = np.zeros(y.shape[1], int)
    start = np.full(y.shape[1], -1)
    brk = np.full(y.shape[1], -1)
    for i in np.where(t >= history_end)[0]:
        begins = c[i] & flags[i] & (run == 0)
        start[begins] = i
        run = np.where(c[i], np.where(flags[i], run + 1, 0), run)
        hit = (run >= m) & (brk < 0)
        brk[hit] = start[hit]
    years = np.where(brk >= 0, t[np.maximum(brk, 0)], np.nan)
    years[np.isnan(beta[:, 0])] = np.nan
    return years.reshape(H, W)


# ---------- Part 1: display ----------

def plot_series(t, y, clear, title="", curves=None, flags=None, brk=None, history_end=None):
    """NDVI of one pixel: clear dates (dots), optional curves {label: (t, values)}, flagged dates (red), break
    (vertical line at the index brk), end of the history (grey area before it)."""
    fig, ax = plt.subplots(figsize=(10, 3))
    if history_end is not None:
        ax.axvspan(t.min(), history_end, color="0.92", label="history")
    ax.plot(t[clear], y[clear], "o", ms=2.5, color="0.35", label="clear dates")
    ax.plot(t[~clear], np.full((~clear).sum(), -0.15), "|", ms=6, color="0.7", label="masked dates")
    for label, (tt, values) in (curves or {}).items():
        ax.plot(tt, values, lw=1.5, label=label)
    if flags is not None:
        ax.plot(t[flags], y[flags], "o", ms=3.5, color="red", label="flagged")
    if brk is not None and brk >= 0:
        ax.axvline(t[brk], color="red", lw=1.5, label="break")
    ax.set_ylim(-0.2, 1.0)
    ax.set_xlabel("year")
    ax.set_ylabel("NDVI")
    ax.set_title(title, fontsize=10)
    ax.legend(fontsize=8, ncol=6, loc="lower left")
    plt.tight_layout()
    plt.show()


def show_maps(maps, titles=None, marks=()):
    """Maps of fit_maps side by side; marks: (row, column) of pixels to circle."""
    settings = {"mean": ("YlGn", 0, 1), "trend": ("RdBu", -0.05, 0.05), "amplitude": ("magma", 0, 0.4),
                "peak": ("twilight", 1, 366)}
    fig, axes = plt.subplots(1, len(maps), figsize=(3.6 * len(maps), 3.4))
    for ax, (name, values) in zip(np.atleast_1d(axes), maps.items()):
        cmap, vmin, vmax = settings.get(name, ("viridis", None, None))
        im = ax.imshow(values, cmap=cmap, vmin=vmin, vmax=vmax, interpolation="nearest")
        for r, c in marks:
            ax.plot(c, r, "o", mfc="none", mec="cyan", ms=9)
        ax.set_title((titles or {}).get(name, name), fontsize=9)
        ax.axis("off")
        plt.colorbar(im, ax=ax, fraction=0.046)
    plt.tight_layout()
    plt.show()


def show_break_maps(maps, marks=()):
    """Maps of the decimal year of the break {title: (H, W)}; grey where there is none; marks: (row, column) of pixels
    to circle on the first map."""
    fig, axes = plt.subplots(1, len(maps), figsize=(4.6 * len(maps), 3.8), squeeze=False)
    cmap = plt.get_cmap("viridis").copy()
    cmap.set_bad("0.85")
    for j, (ax, (title, values)) in enumerate(zip(axes[0], maps.items())):
        im = ax.imshow(np.ma.masked_invalid(values), cmap=cmap, vmin=2019, vmax=2025, interpolation="nearest")
        for r, c in (marks if j == 0 else ()):
            ax.plot(c, r, "o", mfc="none", mec="red", ms=9)
        share = np.isfinite(values).mean()
        ax.set_title(f"{title}\n{100 * share:.0f} % of the pixels with a break", fontsize=9)
        ax.axis("off")
        plt.colorbar(im, ax=ax, fraction=0.046, label="year of the break")
    plt.tight_layout()
    plt.show()


# ---------- Part 2: BreizhCrops, NDVI series ----------

STEP_DAYS = 5                     # one step of the grid
STEPS = 73                        # steps of 2017
SPLITS = ["train", "valid", "test", "belle-ile"]


MIN_FIELDS = 100                  # a class needs at least this many training fields to be kept


def _kept_classes(y, split):
    """BreizhCrops has 9 classes; sunflower, nuts and orchards are almost absent from our training fields (0, 0 and 74):
    only the classes with at least MIN_FIELDS training fields are kept (6). Returns the kept old indices and the
    old -> new map (-1: removed)."""
    kept = np.array([k for k in range(int(y.max()) + 1) if (y[split == "train"] == k).sum() >= MIN_FIELDS])
    new = np.full(int(y.max()) + 1, -1)
    new[kept] = np.arange(kept.size)
    return kept, new


def load_ndvi_series():
    """NDVI of BreizhCrops fields (Sentinel-2 L1C 2017) on a 5-day grid (73 steps from 1 January): the highest NDVI of
    the clear acquisitions of each 5 days, NaN where there is none. Splits by department: train FRH01, valid FRH03,
    test FRH04 (without Belle-Île), belle-ile. ndvi_* (N, 73) with NaN; x_* (N, 1, 73) float32: the same series with
    its gaps filled by linear interpolation, standardised with the training fields (for a network); y_* (N,) declared
    crop; class_names, doy (day of the year of each step); examples: raw acquisitions of four test fields."""
    with np.load(download("tp4_bzh_ndvi.npz")) as f:
        z = {k: f[k] for k in f.files}
    kept, new = _kept_classes(z["y"], z["split"])
    keep_rows = new[z["y"]] >= 0                        # the fields of the removed classes leave every split
    ndvi, split, labels = z["ndvi"][keep_rows], z["split"][keep_rows], new[z["y"][keep_rows]]
    row_of = np.cumsum(keep_rows) - 1                   # row of an original field among the kept ones
    steps = np.arange(ndvi.shape[1])
    filled = np.empty_like(ndvi)
    for i in range(len(ndvi)):
        ok = np.isfinite(ndvi[i])
        filled[i] = np.interp(steps, steps[ok], ndvi[i, ok])
    mean, sd = float(filled[split == "train"].mean()), float(filled[split == "train"].std())
    data = {"class_names": [str(z["class_names"][k]) for k in kept], "doy": z["doy"],
            "examples": [{"name": str(z["example_classes"][k]), "row": int(row_of[int(z[f"example{k}_row"])]),
                          "doy": z[f"example{k}_doy"], "ndvi": z[f"example{k}_ndvi"], "clear": z[f"example{k}_clear"]}
                         for k in range(len(z["example_classes"]))]}
    for name in SPLITS:
        keep = split == name
        data["ndvi_" + name] = ndvi[keep]
        data["x_" + name] = ((filled[keep] - mean) / sd)[:, None].astype(np.float32)
        data["y_" + name] = labels[keep]
    for e in data["examples"]:                          # row of the example among the test fields
        e["row"] = int(np.cumsum(split == "test")[e["row"]] - 1)
    return data


def show_acquisitions(data):
    """For four test fields: NDVI of every 2017 acquisition, clear (dots) or masked (crosses), and the 5-day series."""
    fig, axes = plt.subplots(1, len(data["examples"]), figsize=(15, 2.8), sharey=True)
    for ax, e in zip(axes, data["examples"]):
        ax.plot(e["doy"][~e["clear"]] + 1, e["ndvi"][~e["clear"]], "x", color="0.6", ms=4, label="masked")
        ax.plot(e["doy"][e["clear"]] + 1, e["ndvi"][e["clear"]], "o", color="black", ms=3, label="clear")
        series = data["ndvi_test"][e["row"]]
        ok = np.isfinite(series)                        # empty steps (clouds; 10-day revisit before mid-2017) skipped
        ax.plot(data["doy"][ok], series[ok], "-", color="tab:green", lw=1, label="5-day series")
        ax.set_title(f"{e['name']}: {e['clear'].sum()} clear of {e['clear'].size}", fontsize=9)
        ax.set_xlabel("day of 2017")
    axes[0].set_ylabel("NDVI")
    axes[0].legend(fontsize=7)
    plt.tight_layout()
    plt.show()


def plot_class_curves(data):
    """Median NDVI of each crop over 2017 (training fields; band: quartiles), and the number of fields."""
    names, doy = data["class_names"], data["doy"]
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(12, 3.4), width_ratios=[2.2, 1])
    for k, name in enumerate(names):
        series = data["ndvi_train"][data["y_train"] == k]
        if len(series) < 5:
            continue
        with np.errstate(all="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)          # steps that no field observed
            q1, q2, q3 = np.nanpercentile(series, [25, 50, 75], axis=0)
        ok = np.isfinite(q2)
        ax.plot(doy[ok], q2[ok], color=CLASS_COLORS[k % len(CLASS_COLORS)], lw=1.5, label=name)
        ax.fill_between(doy[ok], q1[ok], q3[ok], color=CLASS_COLORS[k % len(CLASS_COLORS)], alpha=0.10)
    ax.set_xticks([1, 32, 60, 91, 121, 152, 182, 213, 244, 274, 305, 335])
    ax.set_xticklabels(["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"])
    ax.set_ylabel("NDVI")
    ax.legend(fontsize=7, ncol=2)
    counts = np.bincount(data["y_train"], minlength=len(names))
    bx.barh(range(len(names)), counts, color=[CLASS_COLORS[k % len(CLASS_COLORS)] for k in range(len(names))])
    bx.set_yticks(range(len(names)))
    bx.set_yticklabels(names, fontsize=8)
    bx.invert_yaxis()
    bx.set_xlabel("fields (training, FRH01)")
    plt.tight_layout()
    plt.show()


# ---------- Part 2: BreizhCrops, the benchmark input ----------

PRETRAINED = ["LSTM", "TempCNN"]               # the pretrained models compared in the TP


def load_classification():
    """The input of the BreizhCrops benchmark: 45 acquisitions of 2017 drawn at random and sorted, 13 bands of
    Sentinel-2 L1C (reflectance, clouds included), the declared crop (6 classes: sunflower, nuts and orchards,
    almost absent from the training fields, are removed). Same fields and splits as
    load_ndvi_series. x_* (N, 13, 45) float32 standardised per band with the training fields (for your networks);
    raw_* (N, 45, 13) as the package gives it (for its pretrained models); y_* (N,); class_names, bands;
    pretrained_*: {model: predicted classes} of the package's pretrained models (trained on about 500,000 fields of
    FRH01-FRH03), computed once with prepare_breizhcrops.py."""
    with np.load(download("tp4_bzh_classify.npz")) as f:
        z = {k: f[k] for k in f.files}
    kept, new = _kept_classes(z["y"], z["split"])
    keep_rows = new[z["y"]] >= 0                        # the fields of the removed classes leave every split
    raw = z["x"][keep_rows].astype(np.float32)
    split, labels = z["split"][keep_rows], new[z["y"][keep_rows]]
    mean = raw[split == "train"].mean(axis=(0, 1))
    std = raw[split == "train"].std(axis=(0, 1))
    data = {"class_names": [str(z["class_names"][k]) for k in kept], "bands": [str(b) for b in z["bands"]]}
    for name in SPLITS:
        keep = split == name
        data["raw_" + name] = raw[keep]
        data["x_" + name] = ((raw[keep] - mean) / std).transpose(0, 2, 1).copy()
        data["y_" + name] = labels[keep]
        # the pretrained models predict the 9 classes: a removed class (-1) counts as a wrong prediction
        data["pretrained_" + name] = {m: new[z[f"pred_{m}"][keep_rows][keep]] for m in PRETRAINED if f"pred_{m}" in z}
    return data


def random_forest(features_train, y_train, features_test, seed=0):
    """Random forest of 500 trees, classes weighted by their inverse frequency: predicted classes of features_test."""
    from sklearn.ensemble import RandomForestClassifier
    rf = RandomForestClassifier(n_estimators=500, class_weight="balanced", random_state=seed, n_jobs=-1)
    rf.fit(features_train, y_train)
    return rf.predict(features_test)


# ---------- Part 2: networks ----------

def copy_torch_gru(cell, gru):
    """Copy the weights of a one-layer torch.nn.GRU into your GRUCell (attributes Wz, Uz, Wr, Ur, W, U). PyTorch
    writes h_t = (1 - z) h~ + z h_{t-1}, the lecture h_t = (1 - z) h_{t-1} + z h~: the lecture's z is PyTorch's
    1 - z, so the weights and biases of z are copied with a minus sign (sigmoid(-a) = 1 - sigmoid(a))."""
    n = cell.W.weight.shape[0]
    with torch.no_grad():
        wi, wh, bi, bh = gru.weight_ih_l0, gru.weight_hh_l0, gru.bias_ih_l0, gru.bias_hh_l0
        for layer, w, b, sign in [(cell.Ur, wi[:n], bi[:n], 1), (cell.Wr, wh[:n], bh[:n], 1),
                                  (cell.Uz, wi[n:2 * n], bi[n:2 * n], -1), (cell.Wz, wh[n:2 * n], bh[n:2 * n], -1),
                                  (cell.U, wi[2 * n:], bi[2 * n:], 1), (cell.W, wh[2 * n:], bh[2 * n:], 1)]:
            layer.weight.copy_(sign * w)
            layer.bias.copy_(sign * b)


def predict(model, x, device="cpu", batch_size=512):
    """Predicted class of each series of x (N, channels, steps)."""
    model.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(x), batch_size):
            out.append(model(torch.as_tensor(x[i:i + batch_size]).to(device)).argmax(1).cpu().numpy())
    return np.concatenate(out)


def scores(pred, y, n_classes):
    """accuracy, mean_f1 (mean of the F1 of the classes present in y), f1 (per class), confusion (true x predicted),
    pred. A prediction -1 (a class the TP does not keep) counts as wrong."""
    confusion = np.zeros((n_classes, n_classes), int)
    valid = pred >= 0
    np.add.at(confusion, (y[valid], pred[valid]), 1)
    hits = np.diag(confusion)
    count = np.bincount(y, minlength=n_classes)
    precision = hits / np.maximum(confusion.sum(0), 1)
    recall = hits / np.maximum(count, 1)
    f1 = np.where(hits > 0, 2 * precision * recall / np.maximum(precision + recall, 1e-12), 0.0)
    return {"accuracy": float(hits.sum() / len(y)), "mean_f1": float(f1[count > 0].mean()), "f1": f1,
            "confusion": confusion, "pred": pred}


def evaluate(model, x, y, n_classes, device="cpu"):
    """scores() of the predictions of a network."""
    return scores(predict(model, x, device), y, n_classes)


def train(model, data, epochs=30, device="cpu", lr=3e-3, batch_size=64, seed=0):
    """Train a classifier of series: weighted cross-entropy (week 3; weights = square root of the inverse class
    frequency), Adam, batches of 64 series, full backpropagation through time. The weights of the epoch with the
    best mean F1 on the validation set (the validation fields) are kept. Returns the history {"loss": [...], "valid_f1": [...]}."""
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    n_classes = int(max(data["y_train"].max(), data["y_valid"].max()) + 1)
    counts = np.bincount(data["y_train"], minlength=n_classes).astype(np.float32)
    weights = torch.tensor((counts.sum() / np.maximum(counts, 1) / n_classes) ** 0.5).to(device)
    model.to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=lr)
    x = torch.as_tensor(data["x_train"]).to(device)
    y = torch.as_tensor(data["y_train"]).long().to(device)
    history = {"loss": [], "valid_f1": []}
    best, best_state = -1.0, None
    for epoch in range(epochs):
        model.train()
        order = rng.permutation(len(y))
        total = 0.0
        for i in range(0, len(order), batch_size):
            batch = torch.as_tensor(order[i:i + batch_size]).to(device)
            loss = F.cross_entropy(model(x[batch]), y[batch], weight=weights)
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            total += loss.item() * len(batch)
        f1 = evaluate(model, data["x_valid"], data["y_valid"], n_classes, device)["mean_f1"]
        history["loss"].append(total / len(y))
        history["valid_f1"].append(f1)
        if f1 > best:
            best, best_state = f1, {k: v.detach().clone() for k, v in model.state_dict().items()}
        if (epoch + 1) % 5 == 0 or epoch == 0:
            print(f"epoch {epoch + 1:3d}: training loss {total / len(y):.3f}, validation mean F1 {f1:.3f}")
    model.load_state_dict(best_state)
    print(f"kept: epoch {int(np.argmax(history['valid_f1'])) + 1} (validation mean F1 {best:.3f})")
    return history


# ---------- Part 2: display ----------

def plot_histories(histories):
    """Training loss and validation mean F1 of each epoch, one line per model: {name: history of train()}."""
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(11, 3.2))
    for name, h in histories.items():
        epochs = np.arange(1, len(h["loss"]) + 1)
        ax.plot(epochs, h["loss"], label=name)
        bx.plot(epochs, h["valid_f1"], label=name)
    ax.set_xlabel("epoch")
    ax.set_ylabel("training loss")
    bx.set_xlabel("epoch")
    bx.set_ylabel("validation mean F1")
    bx.set_ylim(0, 1)
    ax.legend(fontsize=8)
    plt.tight_layout()
    plt.show()


def plot_input_gradients(models, x, y, device="cpu"):
    """For each model {name: model}: the norm of the gradient of the loss with respect to the input of each step,
    averaged over the series x (N, channels, T) of classes y: how much each date can still change the training."""
    fig, ax = plt.subplots(figsize=(8, 3.2))
    for name, model in models.items():
        model.eval()
        u = torch.as_tensor(x).to(device).requires_grad_(True)
        loss = F.cross_entropy(model(u), torch.as_tensor(y).long().to(device))
        loss.backward()
        ax.semilogy(np.arange(1, u.shape[2] + 1), u.grad.norm(dim=1).mean(0).cpu().numpy(), label=name)
    ax.set_xlabel("step of the series (the last one is read just before the output)")
    ax.set_ylabel("gradient norm (log scale)")
    ax.legend(fontsize=8)
    plt.tight_layout()
    plt.show()


def plot_f1(results, classes):
    """F1 of each class for each method: {method: scores()}."""
    fig, ax = plt.subplots(figsize=(12, 3))
    width = 0.8 / len(results)
    for j, (name, res) in enumerate(results.items()):
        ax.bar(np.arange(len(classes)) + j * width, res["f1"], width,
               label=f"{name}: accuracy {100 * res['accuracy']:.0f} %, mean F1 {100 * res['mean_f1']:.0f} %")
    ax.set_xticks(np.arange(len(classes)) + 0.4 - width / 2)
    ax.set_xticklabels(classes, rotation=45, ha="right", fontsize=8)
    ax.set_ylabel("F1 (test)")
    ax.set_ylim(0, 1)
    ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    plt.tight_layout()
    plt.show()


def plot_confusion(confusion, classes, title=""):
    """Confusion matrix in % of each true class (rows)."""
    share = 100 * confusion / np.maximum(confusion.sum(1, keepdims=True), 1)
    fig, ax = plt.subplots(figsize=(5.6, 4.6))
    ax.imshow(share, cmap="Blues", vmin=0, vmax=100)
    for i in range(len(classes)):
        for j in range(len(classes)):
            if confusion[i, j]:
                ax.text(j, i, f"{share[i, j]:.0f}", ha="center", va="center", fontsize=7,
                        color="white" if share[i, j] > 60 else "black")
    ax.set_xticks(range(len(classes)))
    ax.set_xticklabels(classes, rotation=45, ha="right", fontsize=8)
    ax.set_yticks(range(len(classes)))
    ax.set_yticklabels(classes, fontsize=8)
    ax.set_xlabel("predicted")
    ax.set_ylabel("declared")
    ax.set_title(title, fontsize=9)
    plt.tight_layout()
    plt.show()




# ---------- Checks of the exercises (called at the end of each exercise cell) ----------

def check_wls_fit(wls_fit, X, y, clear):
    """wls_fit must give the coefficients of ordinary least squares on the clear dates only."""
    beta = wls_fit(X, y, clear)
    reference, *_ = np.linalg.lstsq(X[clear], y[clear], rcond=None)
    assert np.shape(beta) == (X.shape[1],) and np.all(np.isfinite(beta)), beta
    assert np.allclose(beta, reference, atol=1e-8), (beta, reference)
    print("wls_fit: OK")


def check_break_test(break_test, t, date, y_forest, clear_forest, y_cut, clear_cut):
    """No break for the forest pixel (also with m = 2), the break of the cut stand on 3 May 2019."""
    assert break_test(t, y_forest, clear_forest)[3] == -1, "the forest pixel should have no break"
    assert break_test(t, y_forest, clear_forest, m=2)[3] == -1, \
        "flags must be consecutive: reset the run on a clear date without a flag"
    brk = break_test(t, y_cut, clear_cut)[3]
    assert brk >= 0, "the cut stand should have a break"
    assert date[brk] == 20190503, f"break found on {date_text(date[brk])}: check the rule (first date of the run)"
    print("break_test: OK")


def check_change_map(change_map, ndvi, t, design):
    """change_map on the forest window must equal break_map (given, vectorised)."""
    start = time.time()
    years = change_map(ndvi["forest"], ndvi["forest_clear"], t)
    print(f"forest window: {time.time() - start:.1f} s")
    reference = break_map(ndvi["forest"], ndvi["forest_clear"], t, design)
    assert np.shape(years) == reference.shape, np.shape(years)
    assert np.array_equal(np.isnan(years), np.isnan(reference)), \
        "not the same pixels with a break as break_map: NaN where break_test returns -1"
    assert np.allclose(years[~np.isnan(reference)], reference[~np.isnan(reference)]), \
        "store the decimal year of the break, t[index], not the index"
    print("change_map: OK")


def check_rnn_cell(RNNCell):
    """h_t = tanh(W h_{t-1} + U u_t) on random inputs."""
    cell = RNNCell(3, 8)
    u, h = torch.randn(4, 3), torch.randn(4, 8)
    assert cell(u, h).shape == (4, 8)
    assert torch.allclose(cell(u, h), torch.tanh(cell.W(h) + cell.U(u))), "h_t = tanh(W h_{t-1} + U u_t)"
    print("RNNCell: OK")


def check_classifier(Classifier, RNNCell, x, device="cpu"):
    """Shape of the scores, h_0 = 0 and every step in order (a series of 3 steps by hand), no softmax, every channel,
    the state on the device of x."""
    model = Classifier(RNNCell(1, 32))
    x = torch.as_tensor(x[:6])
    n_classes = model.head.out_features
    assert model(x).shape == (6, n_classes), model(x).shape
    with torch.no_grad():
        h = torch.zeros(6, 32)
        for step in range(3):
            h = model.cell(x[:, :, step], h)
        try:
            short = model(x[:, :, :3])
        except IndexError:
            raise AssertionError("loop over range(x.shape[2]) steps, not a fixed number") from None
        assert not torch.allclose(short.sum(1), torch.ones(6)), "return the scores before the softmax"
        assert torch.allclose(short, model.head(h), atol=1e-6), "start from h = 0 and use every step in order"
        try:                                            # every channel: the input of 2.7 has 13
            assert Classifier(RNNCell(13, 32))(torch.randn(2, 13, 5)).shape == (2, n_classes)
        except RuntimeError:
            raise AssertionError("use every channel of step t: x[:, :, t]") from None
        try:                                            # the same model on the device of the training
            model.to(device)(x.to(device))
        except RuntimeError as error:
            raise AssertionError(f"on the {device} device: create h with device=x.device ({error})") from None
    print("Classifier: OK,", sum(p.numel() for p in model.parameters()), "weights")


def check_gru_cell(GRUCell):
    """The final state of your cell equals that of torch.nn.GRU with the same weights, on random series."""
    torch.manual_seed(0)
    reference, cell = torch.nn.GRU(3, 32, batch_first=True), GRUCell(3, 32)
    copy_torch_gru(cell, reference)
    series = torch.randn(5, 40, 3)
    h = torch.zeros(5, 32)
    with torch.no_grad():
        for step in range(40):
            h = cell(series[:, step], h)
        expected = reference(series)[1][0]
    assert h.shape == (5, 32), h.shape
    assert torch.allclose(h, expected, atol=1e-5), f"largest difference {(h - expected).abs().max():.2e}"
    print("GRUCell: OK")


def check_harmonic_features(harmonic_features, design, series):
    """Three fields against ordinary least squares on their clear steps."""
    features = harmonic_features(series["ndvi_test"][:3], series["doy"], 2)
    assert np.shape(features) == (3, 5), np.shape(features)
    X = design((series["doy"] - 1) / 365.0, 2, trend=False)
    for i in range(3):
        clear = np.isfinite(series["ndvi_test"][i])
        expected, *_ = np.linalg.lstsq(X[clear], series["ndvi_test"][i][clear], rcond=None)
        assert np.allclose(features[i], expected, atol=1e-6), f"field {i}: fit only on the clear steps"
    print("harmonic_features: OK")
