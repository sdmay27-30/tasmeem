# Render Sub1.Et_*.vtr (openEMS time-domain E-field dump) to image frames, top-down.
# Uses VTK (python3-vtk9) + numpy only; no ParaView Python needed.
import glob, sys
import numpy as np
import vtk
from vtk.util.numpy_support import vtk_to_numpy

simdir, outdir = sys.argv[1], sys.argv[2]
files = sorted(glob.glob(simdir + "/Sub1.Et_*.vtr"))
if not files:
    sys.exit("no Sub1.Et_*.vtr files in " + simdir + " (run with --dump-et)")

def load(fn):
    r = vtk.vtkXMLRectilinearGridReader()
    r.SetFileName(fn)
    r.Update()
    g = r.GetOutput()
    nx, ny, nz = g.GetDimensions()
    arr = g.GetPointData().GetArray("E-Field") or g.GetPointData().GetArray(0)
    e = vtk_to_numpy(arr).reshape(nz, ny, nx, -1)      # x varies fastest
    mag = np.sqrt((e.astype(np.float64) ** 2).sum(axis=3))
    return mag.max(axis=0)                              # strongest value over z -> (ny, nx)

frames = []
for i, f in enumerate(files):
    frames.append(load(f))
    print("PROGRESS %d" % (88 + 7 * (i + 1) // len(files)), flush=True)
vmax = max(f.max() for f in frames) or 1.0              # one fixed range so the pulse stays visible

# simple blue -> cyan -> green -> yellow -> red colormap
stops = np.array([0.0, 0.25, 0.5, 0.75, 1.0])
cols = np.array([[0, 0, 128], [0, 128, 255], [0, 220, 80], [255, 230, 0], [220, 0, 0]], float)
def colorize(a):
    t = np.clip(a / vmax, 0, 1)
    return np.stack([np.interp(t, stops, cols[:, c]) for c in range(3)], axis=-1).astype(np.uint8)

for i, f in enumerate(frames):
    img = colorize(np.flipud(f))                        # flip so +y points up
    with open("%s/et.%04d.ppm" % (outdir, i), "wb") as fh:
        fh.write(b"P6\n%d %d\n255\n" % (img.shape[1], img.shape[0]))
        fh.write(img.tobytes())
print("wrote %d frames" % len(frames))
