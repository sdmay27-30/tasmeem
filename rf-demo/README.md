# RF Demo (far-field and E-field animations)

One-click version of the Qucs-RFlayout demo animations, inside the TASMEEM image.

Double-click **RF Demo** on the desktop, pick the openEMS script (`.m`) that Qucs-RFlayout exported,
click **Run demo**. After a few minutes both animations play in the window and are saved next to the script:

- `NAME_result/NAME-ff-3d-vm.gif`: 3D far field, 20 MHz to 5 GHz
- `NAME_result/NAME-paraview-et.gif`: E-field in time, seen from the top

Command line: `tasmeem-rf-demo ~/work/lpf.m [frames]`

Files
- `tasmeem-rf-demo`: wrapper (Octave + openEMS, then frames, then GIFs; prints `PROGRESS n` for the window)
- `rf_demo_gui.py`: the window (PyQt5)
- `pv_et.py`: turns the openEMS E-field dumps (`*.Et_*.vtr`) into frames using VTK
- `RF-Demo.desktop`: desktop icon
- `Dockerfile.add`: the lines that were added to the main Dockerfile (kept for reference)

Notes
- The far-field plot is scaled to directivity because the raw fields are about 1e-14 V/m; the title still says V/m.
- pv_et.py must run with `/usr/bin/python3` (the openEMS venv python has no vtk).
- Built into the v8 image.
