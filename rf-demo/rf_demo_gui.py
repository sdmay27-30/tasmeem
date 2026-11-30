#!/usr/bin/python3
"""TASMEEM RF Demo: pick an RF Layout openEMS script (.m), click Run, watch the results.

Runs `tasmeem-rf-demo` and then plays the two animated GIFs it makes
(3D far field and time-domain E-field) inside this window.
"""
import os
import sys
from PyQt5.QtCore import QProcess, Qt
from PyQt5.QtGui import QMovie
from PyQt5.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                             QPlainTextEdit, QProgressBar, QPushButton, QTabWidget,
                             QVBoxLayout, QWidget)

WORK = os.path.expanduser("~/work")


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TASMEEM RF Demo")
        self.resize(1000, 760)
        self.proc = None
        self.movies = []
        self.buf = ""

        self.path = QLineEdit()
        self.path.setPlaceholderText("Choose an openEMS script from RF Layout, for example lpf.m")
        guess = os.path.join(WORK, "lpf.m")
        if os.path.exists(guess):
            self.path.setText(guess)
        browse = QPushButton("Browse...")
        browse.clicked.connect(self.browse)
        self.run_btn = QPushButton("Run demo")
        self.run_btn.clicked.connect(self.run)
        top = QHBoxLayout()
        top.addWidget(QLabel("Script (.m):"))
        top.addWidget(self.path, 1)
        top.addWidget(browse)
        top.addWidget(self.run_btn)

        self.info = QLabel("Makes a 3D far-field animation and a time-domain E-field animation. "
                           "It takes a few minutes.")
        self.info.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(140)

        self.tabs = QTabWidget()
        self.ff = QLabel("Far-field animation appears here when the run finishes.")
        self.et = QLabel("E-field animation appears here when the run finishes.")
        for lab in (self.ff, self.et):
            lab.setAlignment(Qt.AlignCenter)
        self.tabs.addTab(self.ff, "3D far field")
        self.tabs.addTab(self.et, "E-field in time")

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.info)
        lay.addWidget(self.bar)
        lay.addWidget(self.log)
        lay.addWidget(self.tabs, 1)

    def browse(self):
        f, _ = QFileDialog.getOpenFileName(self, "Choose an openEMS script", WORK, "Octave scripts (*.m)")
        if f:
            self.path.setText(f)

    def run(self):
        script = self.path.text().strip()
        if not os.path.isfile(script):
            self.log.setPlainText("That file does not exist: " + script)
            return
        self.script = script
        self.log.clear()
        self.buf = ""
        self.bar.setValue(0)
        for lab, txt in ((self.ff, "Far-field animation appears here when the run finishes."),
                         (self.et, "E-field animation appears here when the run finishes.")):
            lab.setMovie(None)
            lab.setText(txt)
        self.movies = []
        self.run_btn.setEnabled(False)
        self.run_btn.setText("Running...")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.read_out)
        self.proc.finished.connect(self.done)
        self.proc.start("/usr/local/bin/tasmeem-rf-demo", [script])

    def read_out(self):
        self.buf += bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        *lines, self.buf = self.buf.split("\n")
        for line in lines:
            if line.startswith("PROGRESS "):
                try:
                    self.bar.setValue(max(self.bar.value(), int(line.split()[1])))
                except ValueError:
                    pass
            elif line.strip():
                self.log.appendPlainText(line)

    def done(self, code, _status):
        self.run_btn.setEnabled(True)
        self.run_btn.setText("Run demo")
        if code != 0:
            self.log.appendPlainText("The run failed. See the messages above.")
            return
        self.bar.setValue(100)
        name = os.path.splitext(os.path.basename(self.script))[0]
        res = os.path.join(os.path.dirname(self.script), name + "_result")
        for lab, fn in ((self.ff, name + "-ff-3d-vm.gif"), (self.et, name + "-paraview-et.gif")):
            p = os.path.join(res, fn)
            if os.path.isfile(p):
                m = QMovie(p)
                lab.setMovie(m)
                m.start()
                self.movies.append(m)
            else:
                lab.setText("Not found: " + p)
        self.log.appendPlainText("Done. GIFs are in " + res)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = Window()
    w.show()
    sys.exit(app.exec_())
