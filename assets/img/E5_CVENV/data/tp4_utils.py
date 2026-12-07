"""Given functions for TP4. Nothing to complete here: your work goes in the notebook.

From the notebook, show_source(break_map) prints one function and show_source() prints the whole file.
"""
import inspect
import os
import shutil
import sys
import urllib.request
import warnings
import zipfile

import matplotlib.pyplot as plt
import numpy as np
import torch
import torch.nn.functional as F

__version__ = "2026.7"

_data_url = None          # course website, set by setup(); "_" so that `from tp4_utils import *` does not overwrite
                          # the DATA_URL of the notebook
CLASS_COLORS = ["#8C564B", "#E07B39", "#1F77B4", "#E8B33A", "#D62728", "#9467BD", "#7F7F7F", "#2CA02C", "#7FBF5F"]


# ---------- Setup and files ----------

def setup(data_url):
    """Prepare the plots, fix the random seeds and return the device: 'cuda' (GPU, e.g. a T4 on Kaggle or Colab) if
    there is one, else 'mps' (Apple GPU), else 'cpu' (part 1 is fine on a CPU; the trainings of parts 2 and 3 are slower)."""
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
    print("No GPU: everything runs on the CPU (the training of part 3 takes several minutes).")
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


# ---------- Part 2: BreizhCrops, forecasting ----------

STEP_DAYS = 5                     # one step of the grid
STEPS = 73                        # steps of 2017
N_LEADS = 6                       # forecasts 1 to 6 steps ahead (5 to 30 days)
SPLITS = ["train", "valid", "test", "belle-ile"]


def load_forecasting():
    """NDVI of BreizhCrops fields (Sentinel-2 L1C 2017), one window per field: the 73 steps of 5 days from 1 January,
    h_0 = 0. NDVI of a step: the highest of the clear acquisitions of the 5 days (NaN if none). Values standardised
    with the training fields: (NDVI - ndvi_mean) / ndvi_sd. Splits by department: train FRH01, valid FRH03, test FRH04
    (without Belle-Île), belle-ile (out-of-distribution test).
    x_* (N, 3, 73) float32: input of each step: the last clear NDVI (carried forward: nothing from the future; 0, the
    mean, before the first one), sine and cosine of the day of the year; y_* (N, 73, 6): the NDVI 1 to 6 steps (5 to
    30 days) after each step where observed, NaN elsewhere; crop_* (N,): declared crop; ndvi_* (N, 73): the series in
    NDVI; class_names, doy, ndvi_mean, ndvi_sd; examples: raw acquisitions of four test fields."""
    with np.load(download("tp4_bzh_forecast.npz")) as f:
        z = {k: f[k] for k in f.files}
    ndvi, split = z["ndvi"], z["split"]
    mean, sd = float(np.nanmean(ndvi[split == "train"])), float(np.nanstd(ndvi[split == "train"]))
    std = (ndvi - mean) / sd
    carried = std.copy()
    for i in range(1, STEPS):
        carried[:, i] = np.where(np.isnan(carried[:, i]), carried[:, i - 1], carried[:, i])
    carried = np.nan_to_num(carried)
    future = np.full(std.shape + (N_LEADS,), np.nan, np.float32)
    for h in range(1, N_LEADS + 1):
        future[:, :-h, h - 1] = std[:, h:]
    phase = (z["doy"] - 1) / 365.0
    x = np.stack([carried, np.broadcast_to(np.sin(2 * np.pi * phase), carried.shape),
                  np.broadcast_to(np.cos(2 * np.pi * phase), carried.shape)], axis=1).astype(np.float32)
    data = {"class_names": [str(c) for c in z["class_names"]], "doy": z["doy"], "ndvi_mean": mean, "ndvi_sd": sd,
            "examples": [{"name": str(z["example_classes"][k]), "row": int(z[f"example{k}_row"]),
                          "doy": z[f"example{k}_doy"], "ndvi": z[f"example{k}_ndvi"], "clear": z[f"example{k}_clear"]}
                         for k in range(len(z["example_classes"]))]}
    for name in SPLITS:
        keep = split == name
        data["x_" + name], data["y_" + name] = x[keep], future[keep]
        data["crop_" + name], data["ndvi_" + name] = z["y"][keep], ndvi[keep]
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


def persistence_forecast(x):
    """Persistence: the last clear NDVI of each step, for the 6 leads. x (N, 3, 73) -> (N, 73, 6)."""
    return np.repeat(x[:, 0, :, None], N_LEADS, axis=2)


def _mean_curve(data, crops=None):
    """Mean standardised NDVI of each step over the training fields (of each crop if crops is given; the region for a
    crop without training fields), interpolated over the steps without any acquisition (before mid-2017 Sentinel-2B
    was not yet operational: one acquisition every 10 days, so every other 5-day step is empty)."""
    std = (data["ndvi_train"] - data["ndvi_mean"]) / data["ndvi_sd"]
    steps = np.arange(std.shape[1])

    def mean_of(rows):
        with np.errstate(all="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            m = np.nanmean(rows, axis=0)
        ok = np.isfinite(m)
        return np.interp(steps, steps[ok], m[ok]).astype(np.float32)

    if crops is None:
        return mean_of(std)
    return np.stack([mean_of(std[data["crop_train"] == k]) if (data["crop_train"] == k).sum() >= 5 else mean_of(std)
                     for k in range(len(data["class_names"]))])


def _at_leads(curve):
    """(..., 73) curve -> (..., 73, 6): its value 1 to 6 steps later (NaN after the end of the year)."""
    out = np.full(curve.shape + (N_LEADS,), np.nan, np.float32)
    for h in range(1, N_LEADS + 1):
        out[..., :-h, h - 1] = curve[..., h:]
    return out


def regional_mean_forecast(data, split):
    """The mean season of the region: mean NDVI of the training fields at the date of each forecast."""
    n = data["x_" + split].shape[0]
    return np.broadcast_to(_at_leads(_mean_curve(data)), (n, STEPS, N_LEADS)).copy()


def crop_mean_forecast(data, split):
    """The mean season of the declared crop: mean NDVI of the training fields of the same crop."""
    return _at_leads(_mean_curve(data, crops=True))[data["crop_" + split]]


def with_crop_input(data):
    """A copy of the forecasting data whose inputs get 9 more channels: the declared crop of the field (one-hot), the
    same at every step."""
    out = dict(data)
    n_classes = len(data["class_names"])
    for split in SPLITS:
        x = data["x_" + split]
        onehot = np.eye(n_classes, dtype=np.float32)[data["crop_" + split]]
        out["x_" + split] = np.concatenate([x, np.repeat(onehot[:, :, None], x.shape[2], axis=2)], axis=1)
    return out


def forecast_errors(pred, y, scale=1.0):
    """Mean absolute error of each lead (6,), over the valid targets, multiplied by `scale` (ndvi_sd: in NDVI)."""
    valid = np.isfinite(y) & np.isfinite(pred)
    return np.array([np.abs(pred[..., h] - y[..., h])[valid[..., h]].mean() for h in range(y.shape[-1])]) * scale


def predict_forecaster(model, x, device="cpu", batch_size=1024):
    """Forecasts of a network for the windows x (N, channels, steps): (N, steps, leads) array."""
    model.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(x), batch_size):
            out.append(model(torch.as_tensor(x[i:i + batch_size]).to(device)).cpu().numpy())
    return np.concatenate(out)


def train_forecaster(model, data, loss_function, epochs=20, device="cpu", lr=3e-3, batch_size=256, seed=0):
    """Train a forecaster with your loss_function(pred, target): Adam, batches of 256 windows, gradient clipping at 1,
    backpropagation through all the steps. The weights of the epoch with the lowest mean absolute error on the
    validation fields (FRH03) are
    kept (error in NDVI). Returns the history {"loss": [...], "valid_mae": [...]}."""
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    model.to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=lr)
    x = torch.as_tensor(data["x_train"]).to(device)
    y = torch.as_tensor(data["y_train"]).to(device)
    history = {"loss": [], "valid_mae": []}
    best, best_state = np.inf, None
    for epoch in range(epochs):
        model.train()
        order = rng.permutation(len(x))
        total, count = 0.0, 0
        for i in range(0, len(order), batch_size):
            batch = torch.as_tensor(order[i:i + batch_size]).to(device)
            loss = loss_function(model(x[batch]), y[batch])
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            total += loss.item() * len(batch)
            count += len(batch)
        mae = float(forecast_errors(predict_forecaster(model, data["x_valid"], device), data["y_valid"]).mean() * data.get("ndvi_sd", 1.0))
        history["loss"].append(total / count)
        history["valid_mae"].append(mae)
        if mae < best:
            best, best_state = mae, {k: v.detach().clone() for k, v in model.state_dict().items()}
        print(f"epoch {epoch + 1:3d}: training loss {total / count:.4f}, validation error {mae:.4f}")
    model.load_state_dict(best_state)
    print(f"kept: epoch {int(np.argmin(history['valid_mae'])) + 1} (validation error {best:.4f})")
    return history


# ---------- Part 2: display ----------

def plot_lead_errors(errors, title="test fields (FRH04)"):
    """Mean absolute error (NDVI) against the lead time, one line per method: {name: (6,) array}."""
    fig, ax = plt.subplots(figsize=(6.5, 3.4))
    days = np.arange(1, N_LEADS + 1) * STEP_DAYS
    for name, e in errors.items():
        ax.plot(days, e, "o-", label=name)
    ax.set_xticks(days)
    ax.set_xlabel("lead time (days)")
    ax.set_ylabel("mean absolute error (NDVI)")
    ax.set_title(title, fontsize=9)
    ax.set_ylim(0, None)
    ax.legend(fontsize=8)
    plt.tight_layout()
    plt.show()


def plot_error_by_date(preds, y, scale, lead=3):
    """Mean absolute error (NDVI) at one lead (in steps) against the date of issue, one line per method."""
    fig, ax = plt.subplots(figsize=(10, 3.2))
    day = np.arange(STEPS) * STEP_DAYS + 1
    valid = np.isfinite(y[..., lead - 1])
    for name, p in preds.items():
        ok = valid & np.isfinite(p[..., lead - 1])
        err = np.where(ok, np.abs(p[..., lead - 1] - y[..., lead - 1]), 0.0)
        has = ok.sum(0) > 0                             # steps without any observation are skipped, not broken
        ax.plot(day[has], err.sum(0)[has] / ok.sum(0)[has] * scale, label=name)
    ax.set_xticks([1, 32, 60, 91, 121, 152, 182, 213, 244, 274, 305, 335])
    ax.set_xticklabels(["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"])
    ax.set_xlabel("date of issue (2017)")
    ax.set_ylabel(f"error at {STEP_DAYS * lead} days (NDVI)")
    ax.legend(fontsize=8)
    plt.tight_layout()
    plt.show()


def plot_errors_by_crop(preds, data, split="test", lead=3):
    """Mean absolute error (NDVI) at one lead for each declared crop, one bar per method."""
    y, crops, names = data["y_" + split][..., lead - 1], data["crop_" + split], data["class_names"]
    present = [k for k in range(len(names)) if (crops == k).sum() >= 5]
    fig, ax = plt.subplots(figsize=(10, 3.2))
    width = 0.8 / len(preds)
    for j, (name, p) in enumerate(preds.items()):
        e = []
        for k in present:
            ok = (crops == k)[:, None] & np.isfinite(y) & np.isfinite(p[..., lead - 1])
            e.append(np.abs(p[..., lead - 1] - y)[ok].mean() * data["ndvi_sd"])
        ax.bar(np.arange(len(present)) + j * width, e, width, label=name)
    ax.set_xticks(np.arange(len(present)) + 0.4 - width / 2)
    ax.set_xticklabels([f"{names[k].replace(' ', chr(10))}\n({(crops == k).sum()} fields)" for k in present], fontsize=7)
    ax.set_ylabel(f"error at {STEP_DAYS * lead} days (NDVI)")
    ax.legend(fontsize=8)
    plt.tight_layout()
    plt.show()


def plot_forecast_example(data, preds, n, issues=(18, 30, 40, 50), split="test"):
    """One field n: the clear NDVI (dots), the input carried forward (grey steps) and, for a few dates of issue (step
    indices), the 6 forecasts of each method; values in NDVI."""
    sd, mean = data["ndvi_sd"], data["ndvi_mean"]
    day = data["doy"]
    x, obs = data["x_" + split][n, 0] * sd + mean, data["ndvi_" + split][n]
    fig, ax = plt.subplots(figsize=(10, 3.4))
    ax.step(day, x, where="post", color="0.6", lw=1, label="input: last clear NDVI")
    ax.plot(day, obs, "o", color="black", ms=2.5, label="clear NDVI")
    colors = plt.rcParams["axes.prop_cycle"].by_key()["color"]
    leads = np.arange(1, N_LEADS + 1) * STEP_DAYS
    for j, (name, p) in enumerate(preds.items()):
        for k, s in enumerate(issues):
            ax.plot(day[s] + leads, p[n, s] * sd + mean, "-", color=colors[j], lw=1.6, label=name if k == 0 else None)
    for s in issues:
        ax.axvline(day[s], color="0.85", lw=0.8, zorder=0)
    ax.set_title(f"test field {n}, {data['class_names'][data['crop_' + split][n]]}; vertical lines: dates of issue",
                 fontsize=9)
    ax.set_xlabel("day of 2017")
    ax.set_ylabel("NDVI")
    ax.legend(fontsize=8, ncol=4, loc="upper left")
    plt.tight_layout()
    plt.show()


# ---------- Part 3: BreizhCrops, classification ----------

PRETRAINED = ["LSTM", "TempCNN", "Transformer"]


def load_classification():
    """The input of the BreizhCrops benchmark: 45 acquisitions of 2017 drawn at random and sorted, 13 bands of
    Sentinel-2 L1C (reflectance, clouds included), the declared crop (9 classes). Same fields and splits as
    load_forecasting. x_* (N, 13, 45) float32 standardised per band with the training fields (for your networks);
    raw_* (N, 45, 13) as the package gives it (for its pretrained models); y_* (N,); class_names, bands;
    pretrained_*: {model: predicted classes} of the package's pretrained models (trained on about 500,000 fields of
    FRH01-FRH03), computed once with prepare_breizhcrops.py."""
    with np.load(download("tp4_bzh_classify.npz")) as f:
        z = {k: f[k] for k in f.files}
    raw = z["x"].astype(np.float32)
    split = z["split"]
    mean = raw[split == "train"].mean(axis=(0, 1))
    std = raw[split == "train"].std(axis=(0, 1))
    data = {"class_names": [str(c) for c in z["class_names"]], "bands": [str(b) for b in z["bands"]]}
    for name in SPLITS:
        keep = split == name
        data["raw_" + name] = raw[keep]
        data["x_" + name] = ((raw[keep] - mean) / std).transpose(0, 2, 1).copy()
        data["y_" + name] = z["y"][keep]
        data["pretrained_" + name] = {m: z[f"pred_{m}"][keep] for m in PRETRAINED if f"pred_{m}" in z}
    return data


def plot_class_curves(data):
    """Median NDVI of each crop over 2017 (training fields; band: quartiles), and the number of fields."""
    names, doy = data["class_names"], data["doy"]
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(12, 3.4), width_ratios=[2.2, 1])
    for k, name in enumerate(names):
        series = data["ndvi_train"][data["crop_train"] == k]
        if len(series) < 5:
            continue
        with np.errstate(all="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)          # steps that no field observed
            q1, q2, q3 = np.nanpercentile(series, [25, 50, 75], axis=0)
        ok = np.isfinite(q2)
        doy_ok, q1, q2, q3 = doy[ok], q1[ok], q2[ok], q3[ok]
        ax.plot(doy_ok, q2, color=CLASS_COLORS[k % len(CLASS_COLORS)], lw=1.5, label=name)
        ax.fill_between(doy_ok, q1, q3, color=CLASS_COLORS[k % len(CLASS_COLORS)], alpha=0.10)
    ax.set_xticks([1, 32, 60, 91, 121, 152, 182, 213, 244, 274, 305, 335])
    ax.set_xticklabels(["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"])
    ax.set_ylabel("NDVI")
    ax.legend(fontsize=7, ncol=2)
    counts = np.bincount(data["crop_train"], minlength=len(names))
    bx.barh(range(len(names)), counts, color=[CLASS_COLORS[k % len(CLASS_COLORS)] for k in range(len(names))])
    bx.set_yticks(range(len(names)))
    bx.set_yticklabels(names, fontsize=8)
    bx.invert_yaxis()
    bx.set_xlabel("fields (training, FRH01)")
    plt.tight_layout()
    plt.show()


# ---------- Networks (parts 2 and 3) ----------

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
    """accuracy, mean_f1 (mean of the F1 of the classes), f1 (per class), confusion (true x predicted), pred."""
    confusion = np.zeros((n_classes, n_classes), int)
    np.add.at(confusion, (y, pred), 1)
    hits = np.diag(confusion)
    precision = hits / np.maximum(confusion.sum(0), 1)
    recall = hits / np.maximum(confusion.sum(1), 1)
    f1 = np.where(hits > 0, 2 * precision * recall / np.maximum(precision + recall, 1e-12), 0.0)
    present = confusion.sum(1) > 0
    return {"accuracy": float(hits.sum() / len(y)), "mean_f1": float(f1[present].mean()), "f1": f1,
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


# ---------- Part 3: display ----------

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


