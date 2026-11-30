"""Given functions for TP3. Nothing to complete here: your work goes in the notebook.

From the notebook, show_source(show_maps) prints one function and show_source() prints the whole file.
"""
import inspect
import os
import shutil
import sys
import urllib.request
import zipfile

import matplotlib.pyplot as plt
import numpy as np
import torch

__version__ = "2026.6"

_data_url = None          # course website, set by setup(); "_" so that `from tp3_utils import *` does not overwrite
                          # the DATA_URL of the notebook


# ---------- Setup and files ----------

def setup(data_url):
    """Prepare the plots, fix the random seeds and return the device: 'cuda' (GPU) if there is one, else 'cpu'."""
    global _data_url
    _data_url = data_url
    plt.rcParams["figure.dpi"] = 100
    torch.manual_seed(0)
    np.random.seed(0)
    if torch.cuda.is_available():
        device = "cuda"
        print("GPU found:", torch.cuda.get_device_name(0))
    elif torch.backends.mps.is_available():
        device = "mps"
        print("Apple GPU found (mps)")
    else:
        device = "cpu"
        print("No GPU: everything runs on the CPU, each training takes several minutes.")
    return device


def get_file(name):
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


# ---------- Data ----------

def load_floods():
    """Sentinel-1 crops of Sen1Floods11: x_train, x_valid, x_test, x_bolivia (N, 2, 256, 256) float32 backscatter
    in dB (VV, VH); y_* (N, 256, 256) int64 labels: -1 no data, 0 dry, 1 water."""
    with np.load(get_file("tp3_floods.npz")) as f:
        data = {}
        for split in ["train", "valid", "test", "bolivia"]:
            data["x_" + split] = f["x_" + split].astype(np.float32) / 4 - 50          # stored as (dB + 50) x 4
            data["y_" + split] = f["y_" + split].astype(np.int64)
    return data


def augment_pair(x, y):
    """Same random flip and rotation by a multiple of 90 degrees for a batch of images (N, C, H, W) and labels."""
    if np.random.rand() < 0.5:
        x = x.flip(-1)
        y = y.flip(-1)
    k = np.random.randint(4)
    x = torch.rot90(x, k, (-2, -1)).contiguous()
    y = torch.rot90(y, k, (-2, -1)).contiguous()
    return x, y


# ---------- Display ----------

def radar_image(chip):
    """Grey image (H, W) of the VV band of one chip (2, H, W), in [0, 1]: from -25 dB (black) to 0 dB (white)."""
    return np.clip((chip[0] + 25) / 25, 0, 1)


def flood_colors(labels):
    """Label or prediction map -> RGB: water blue, dry white, no data grey."""
    rgb = np.ones(labels.shape + (3,))
    rgb[labels == 1] = [0.12, 0.47, 0.71]
    rgb[labels < 0] = [0.6, 0.6, 0.6]
    return rgb


def error_colors(pred, labels):
    """Map of the errors on water: hit blue, false alarm orange, missed purple, correct dry light grey, no data grey."""
    rgb = np.ones(labels.shape + (3,)) * 0.93
    rgb[(pred == 1) & (labels == 1)] = [0.12, 0.47, 0.71]
    rgb[(pred == 1) & (labels == 0)] = [0.82, 0.48, 0.13]
    rgb[(pred == 0) & (labels == 1)] = [0.43, 0.24, 0.51]
    rgb[labels < 0] = [0.6, 0.6, 0.6]
    return rgb


def show_rows(rows, titles, size=2.4):
    """Show a table of images: `rows` is a list of lists of (H, W) or (H, W, 3) arrays."""
    fig, axes = plt.subplots(len(rows), len(rows[0]), figsize=(size * len(rows[0]), size * len(rows) + 0.3),
                             squeeze=False)
    for i in range(len(rows)):
        for j in range(len(rows[i])):
            axes[i, j].imshow(rows[i][j], cmap="gray", vmin=0, vmax=1, interpolation="nearest")
            axes[i, j].axis("off")
    for j in range(len(titles)):
        axes[0, j].set_title(titles[j], fontsize=9)
    plt.tight_layout()
    plt.show()


def show_vv_threshold(x, labels, threshold, score_function, shown):
    """Grey-level histogram of VV, the error maps of `shown` chips for VV < threshold, and the scores of
    score_function(pred, labels) on all the chips."""
    pred = (x[:, 0] < threshold).astype(int)
    iou, precision, recall = score_function(pred, labels)
    vv = x[:, 0, ::4, ::4]                                        # one pixel in 16 is enough for the histogram
    fig, axes = plt.subplots(1, 1 + len(shown), figsize=(4.6 + 2.9 * len(shown), 3.2),
                             width_ratios=[1.6] + [1] * len(shown))
    bins = np.arange(-35.125, 5, 0.5)                             # 0.5 dB bins, aligned on the 0.25 dB steps of the data
    axes[0].hist(vv.ravel(), bins=bins, color="gray")
    axes[0].axvline(threshold, color="magenta", linewidth=2)
    axes[0].set_xlabel("VV (dB)")
    axes[0].set_ylabel("number of pixels")
    axes[0].set_title(f"VV < {threshold:.1f} dB: IoU {iou:.3f}, precision {precision:.2f}, recall {recall:.2f}",
                      fontsize=9)
    for ax, i in zip(axes[1:], shown):
        ax.imshow(error_colors(pred[i], labels[i]), interpolation="nearest")
        ax.set_title(f"chip {i}: hit blue, false alarm orange,\nmissed purple", fontsize=8)
        ax.axis("off")
    plt.tight_layout()
    plt.show()


def threshold_app(x, labels, score_function, shown, start=0.0):
    """show_vv_threshold with a slider for the threshold. Without ipywidgets: one figure, for `start`."""
    def draw(threshold):
        show_vv_threshold(x, labels, threshold, score_function, shown)

    try:
        import ipywidgets
    except ImportError:
        draw(start)
        return
    slider = ipywidgets.FloatSlider(value=start, min=-30, max=0, step=0.5, description="threshold (dB)",
                                    continuous_update=False, layout={"width": "60%"},
                                    style={"description_width": "initial"})
    ipywidgets.interact(draw, threshold=slider)


def plot_histories(histories):
    """Training loss and validation water IoU of each epoch, one line per model: {name: {"loss": [...], "val_iou": [...]}}."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 3))
    for name, h in histories.items():
        epochs = range(1, len(h["loss"]) + 1)
        ax1.plot(epochs, h["loss"], label=name)
        ax2.plot(epochs, h["val_iou"], label=name)
    ax1.set_xlabel("epoch")
    ax1.set_ylabel("training loss")
    ax2.set_xlabel("epoch")
    ax2.set_ylabel("validation water IoU")
    ax2.legend(fontsize=8)
    plt.tight_layout()
    plt.show()
