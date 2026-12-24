"""3D-Vorschau für eigene Ansichten: Teil in einer physikalisch berechneten Lage auf dem Tisch,
Kamera kreist wie in CAD. Der Bildausschnitt wird genau wie in Blender berechnet
(scene.fit_camera + Objektivverschiebung), damit das Probebild dasselbe zeigt.

Maus: links ziehen = Kamera kreisen, rechts/mittlere Taste (oder Strg + links) = Ausschnitt verschieben,
Umschalt + links = Teil auf dem Tisch drehen, Rad = näher/weiter.
"""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QMatrix4x4, QPainter, QPen, QPolygonF, QSurfaceFormat
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLVertexArrayObject
from PySide6.QtOpenGLWidgets import QOpenGLWidget

GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT = 0x4000, 0x0100
GL_DEPTH_TEST, GL_BLEND, GL_TRIANGLES, GL_FLOAT = 0x0B71, 0x0BE2, 0x0004, 0x1406
GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA = 0x0302, 0x0303
SENSOR = 36.0

VS = """#version 330 core
layout(location=0) in vec3 p; layout(location=1) in vec3 n;
uniform mat4 mvp; uniform mat4 model;
out vec3 wn; out vec3 wp;
void main(){ vec4 w = model*vec4(p,1.0); wp = w.xyz; wn = mat3(model)*n; gl_Position = mvp*vec4(p,1.0); }"""
FS_PART = """#version 330 core
in vec3 wn; in vec3 wp; out vec4 o; uniform vec3 eye;
void main(){
  vec3 n = normalize(wn); vec3 v = normalize(eye-wp); if(dot(n,v)<0.0) n=-n;
  vec3 key = normalize(vec3(-1.3,-0.6,1.4)); vec3 fill = normalize(vec3(1.2,-0.9,0.3));
  float hemi = 0.5 + 0.5*n.z;                                   // Himmel oben, Tisch unten
  // weiche, umhüllende Lichter: die winzigen Bahnen bleiben sichtbar, flimmern aber nicht hart
  float d = (0.35 + 0.65*dot(n,key))*0.62 + max(dot(n,fill),0.0)*0.16 + mix(0.08, 0.22, hemi);
  vec3 h = normalize(key + v);
  float spec = pow(max(dot(n,h),0.0), 24.0)*0.10;               // matter Kunststoff
  float rim = pow(1.0-max(dot(n,v),0.0),4.0)*0.12;
  vec3 c = vec3(0.30,0.30,0.32)*d + vec3(spec) + vec3(0.55,0.40,0.85)*rim;
  o = vec4(pow(c, vec3(1.0/2.2)),1.0); }"""
FS_FLOOR = """#version 330 core
in vec3 wn; in vec3 wp; out vec4 o;
uniform vec2 sc; uniform vec2 sr; uniform float yawc; uniform float yaws; uniform float grid;
void main(){
  vec2 q = wp.xy - sc; q = vec2(q.x*yawc + q.y*yaws, -q.x*yaws + q.y*yawc);
  float e = length(q / max(sr, vec2(1e-4)));
  float sh = 1.0 - 0.55*(1.0 - smoothstep(0.75, 1.35, e));
  vec2 g = abs(fract(wp.xy/grid - 0.5) - 0.5) / fwidth(wp.xy/grid);
  float line = 1.0 - min(min(g.x,g.y),1.0);
  float fade = exp(-length(wp.xy - sc) / (grid*12.0));
  vec3 c = vec3(0.075,0.075,0.085) + vec3(0.06)*line*fade;
  o = vec4(pow(c*sh, vec3(1.0/2.2)), 1.0); }"""


def view_direction(az_deg: float, el_deg: float) -> np.ndarray:
    az, el = math.radians(az_deg), math.radians(el_deg)
    return np.array([math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)])


def film_mm(real: bool, aspect: float) -> float:
    """Wie scene.film_mm: lange Bildkante auf dem Sensor (Vollformat 36 x 24 mm, 1:1 und 4:5 als Zuschnitt)."""
    return min(36.0, 24.0 * max(aspect, 1.0 / aspect)) if real else SENSOR


def fit_camera(lo, hi, direction, lens_mm, aspect, margin, shift=0.0, sensor=SENSOR):
    """Wie scene.fit_camera: (Kameraposition, Ziel, right, up, fwd)."""
    target = (lo + hi) / 2
    fwd = -direction / np.linalg.norm(direction)
    up_ref = np.array([0, 0, 1.0]) if abs(fwd[2]) < 0.99 else np.array([0, 1.0, 0])
    right = np.cross(fwd, up_ref)
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    tan_w = sensor / 2 / lens_mm if aspect >= 1 else sensor / 2 / lens_mm * aspect
    tan_h = tan_w / aspect
    dist = 0.0
    for x in (lo[0], hi[0]):
        for y in (lo[1], hi[1]):
            for z in (lo[2], hi[2]):
                rel = np.array([x, y, z]) - target
                a, b, c = rel @ right, rel @ up, rel @ -fwd
                th = tan_h * max(0.2, 1 + 2 * shift if b > 0 else 1 - 2 * shift)
                dist = max(dist, c + abs(a) * margin / tan_w, c + abs(b) * margin / th)
    return target - fwd * dist, target, right, up, fwd, tan_w, tan_h, dist


def _u(prog, name: str, *vals):
    """Uniform setzen (über die Position: PySide6 kennt für Namen keine einzelnen Floats)."""
    loc = prog.uniformLocation(name)
    if loc >= 0:
        prog.setUniformValue(loc, *vals)


def _qm(m: np.ndarray) -> QMatrix4x4:
    return QMatrix4x4(*[float(v) for v in m.reshape(-1)])


class Viewer3D(QOpenGLWidget):
    changed = Signal()

    def __init__(self, parent=None):
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.CoreProfile)
        fmt.setDepthBufferSize(24)
        fmt.setSamples(8)
        super().__init__(parent)
        self.setFormat(fmt)
        self.setMinimumSize(480, 320)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)          # Ansichtswürfel: Fläche unter der Maus hervorheben
        self.verts = None            # (n,3) float32, Weltkoordinaten (m) in der Lage
        self.tri = None              # Vertexdaten für GL (pos+normal, flach)
        self.lens, self.margin, self.shift, self.real = 50.0, 1.4, 0.12, False
        self.fmt = "16:9"
        self.az, self.el, self.yaw, self.zoom = -35.0, 20.0, 0.0, 1.0
        self.pan_x, self.pan_y = 0.0, 0.0      # Bildausschnitt verschieben (Anteil Bildbreite/-höhe)
        self._upload = False
        self._drag = None
        self.allow_yaw = True
        self.message = "Kein Modell geladen"

    # ------------------------------------------------------------------ Daten
    def set_mesh(self, verts: np.ndarray, faces: np.ndarray):
        v = verts.astype(np.float32)
        tri = v[faces]                                    # (m,3,3)
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])        # Länge ~ Fläche
        vn = np.zeros_like(v)
        for k in range(3):
            np.add.at(vn, faces[:, k], n)
        vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        # Rundungen weich, echte Kanten (> 30°) scharf: so wirken CAD-Flächen sauber und eben
        nn = vn[faces]                                                   # (m,3,3)
        sharp = np.einsum("mkj,mj->mk", nn, n) < 0.866
        nn = np.where(sharp[:, :, None], n[:, None, :], nn)
        self.tri = np.concatenate([tri, nn], axis=2).reshape(-1, 6).astype(np.float32)
        self.verts = v
        lo, hi = v.min(axis=0), v.max(axis=0)
        self.centre = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, 0.0], np.float32)
        self.message = ""
        self._upload = True
        self._bbox_cache = None
        self.update()

    def set_params(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.el = min(85.0, max(2.0, self.el))
        self.zoom = min(4.0, max(0.12, self.zoom))
        self.pan_x = min(4.0, max(-4.0, self.pan_x))
        self.pan_y = min(4.0, max(-4.0, self.pan_y))
        self.az = ((self.az + 180.0) % 360.0) - 180.0
        self.yaw %= 360.0
        self.update()
        self.changed.emit()

    def yaw_matrix(self) -> np.ndarray:
        c, s = math.cos(math.radians(self.yaw)), math.sin(math.radians(self.yaw))
        m = np.eye(4)
        m[:2, :2] = [[c, -s], [s, c]]
        t = self.centre.astype(np.float64)
        m[:3, 3] = t - m[:3, :3] @ t
        return m

    def _bbox(self):
        key = round(self.yaw, 3)
        if getattr(self, "_bbox_cache", None) and self._bbox_cache[0] == key:
            return self._bbox_cache[1]
        m = self.yaw_matrix()
        w = self.verts.astype(np.float64) @ m[:3, :3].T + m[:3, 3]
        res = (w.min(axis=0), w.max(axis=0))
        self._bbox_cache = (key, res)
        return res

    # ------------------------------------------------------------------ GL
    def initializeGL(self):
        self.gl = self.context().functions()
        self.prog = self._program(FS_PART)
        self.floor_prog = self._program(FS_FLOOR)
        self.vao = QOpenGLVertexArrayObject()
        self.vao.create()
        self.vbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        self.vbo.create()
        self.fvao = QOpenGLVertexArrayObject()
        self.fvao.create()
        self.fvbo = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        self.fvbo.create()
        self.n_tri = 0

    def _program(self, fs):
        p = QOpenGLShaderProgram(self)
        p.addShaderFromSourceCode(QOpenGLShader.Vertex, VS)
        p.addShaderFromSourceCode(QOpenGLShader.Fragment, fs)
        p.link()
        return p

    def _fill(self, vao, vbo, prog, data: np.ndarray):
        vao.bind()
        vbo.bind()
        b = data.tobytes()
        vbo.allocate(b, len(b))
        prog.bind()
        prog.enableAttributeArray(0)
        prog.setAttributeBuffer(0, GL_FLOAT, 0, 3, 24)
        prog.enableAttributeArray(1)
        prog.setAttributeBuffer(1, GL_FLOAT, 12, 3, 24)
        vao.release()

    def frame_rect(self) -> QRectF:
        w, h = self.width(), self.height()
        a = 16 / 9 if self.fmt == "16:9" else 9 / 16
        fw = min(w * 0.94, h * 0.94 * a)
        fh = fw / a
        return QRectF((w - fw) / 2, (h - fh) / 2, fw, fh)

    def camera(self):
        lo, hi = self._bbox()
        aspect = 16 / 9 if self.fmt == "16:9" else 9 / 16
        eye, target, right, up, fwd, tan_w, tan_h, dist = fit_camera(
            lo, hi, view_direction(self.az, self.el), self.lens, aspect, self.margin * self.zoom, self.shift,
            film_mm(self.real, aspect))
        # Ausschnitt: Kamera parallel zur Bildebene verschieben (wie scene.pan_camera in Blender)
        off = right * (self.pan_x * 2 * dist * tan_w) + up * (self.pan_y * 2 * dist * tan_h)
        return eye + off, target + off, right, up, fwd, tan_w, tan_h, dist

    def paintGL(self):
        gl = self.gl
        gl.glEnable(GL_DEPTH_TEST)
        gl.glClearColor(0.05, 0.05, 0.06, 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        if self.verts is None:
            self._overlay()
            return
        if self._upload:
            self._fill(self.vao, self.vbo, self.prog, self.tri)
            self.n_tri = len(self.tri)
            self._upload = False
        eye, target, right, up, fwd, tan_w, tan_h, dist = self.camera()
        # Ansicht (lookAt)
        V = np.eye(4)
        V[0, :3], V[1, :3], V[2, :3] = right, up, -fwd
        V[:3, 3] = -V[:3, :3] @ eye
        # Projektion: Rahmen im Widget, Objektivverschiebung wie Blender (shift_y)
        r = self.frame_rect()
        W, H = max(self.width(), 1), max(self.height(), 1)
        sx, sy = r.width() / (W * tan_w), r.height() / (H * tan_h)
        shift_ndc = 2 * self.shift * r.height() / H
        shift_x = 0.0
        n_, f_ = dist * 0.02, dist * 60
        P = np.array([[sx, 0, shift_x, 0], [0, sy, shift_ndc, 0],
                      [0, 0, -(f_ + n_) / (f_ - n_), -2 * f_ * n_ / (f_ - n_)], [0, 0, -1, 0]])
        M = self.yaw_matrix()
        dpr = self.devicePixelRatioF()
        gl.glViewport(0, 0, int(W * dpr), int(H * dpr))
        # Tisch
        lo, hi = self._bbox()
        size = float(np.linalg.norm(hi - lo))
        s = size * 30
        c = self.centre
        quad = np.array([[c[0] - s, c[1] - s, 0], [c[0] + s, c[1] - s, 0], [c[0] + s, c[1] + s, 0],
                         [c[0] - s, c[1] - s, 0], [c[0] + s, c[1] + s, 0], [c[0] - s, c[1] + s, 0]], np.float32)
        fq = np.concatenate([quad, np.tile([[0, 0, 1]], (6, 1))], 1).astype(np.float32)
        self._fill(self.fvao, self.fvbo, self.floor_prog, fq)
        fp = self.floor_prog
        fp.bind()
        _u(fp, "mvp", _qm(P @ V))
        _u(fp, "model", _qm(np.eye(4)))
        ext = (hi - lo) / 2
        _u(fp, "sc", float((lo[0] + hi[0]) / 2), float((lo[1] + hi[1]) / 2))
        _u(fp, "sr", float(ext[0] * 1.1 + 1e-4), float(ext[1] * 1.1 + 1e-4))
        _u(fp, "yawc", 1.0)
        _u(fp, "yaws", 0.0)
        _u(fp, "grid", 0.01)
        self.fvao.bind()
        gl.glDrawArrays(GL_TRIANGLES, 0, 6)
        self.fvao.release()
        # Teil
        self.prog.bind()
        _u(self.prog, "mvp", _qm(P @ V @ M))
        _u(self.prog, "model", _qm(M))
        _u(self.prog, "eye", float(eye[0]), float(eye[1]), float(eye[2]))
        self.vao.bind()
        gl.glDrawArrays(GL_TRIANGLES, 0, self.n_tri)
        self.vao.release()
        self._overlay()

    def _overlay(self):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.frame_rect()
        dim = QColor(0, 0, 0, 150)
        W, H = self.width(), self.height()
        p.fillRect(QRectF(0, 0, W, r.top()), dim)
        p.fillRect(QRectF(0, r.bottom(), W, H - r.bottom()), dim)
        p.fillRect(QRectF(0, r.top(), r.left(), r.height()), dim)
        p.fillRect(QRectF(r.right(), r.top(), W - r.right(), r.height()), dim)
        p.setPen(QPen(QColor(155, 115, 248, 200), 1.5))
        p.drawRect(r)
        p.setPen(QColor(200, 200, 210))
        if self.message:
            p.drawText(r, Qt.AlignCenter, self.message)
        else:
            p.drawText(QPointF(r.left() + 10, r.bottom() - 10),
                       f"Kamera {self.az:+.0f}° / {self.el:.0f}° hoch  ·  Teil gedreht {self.yaw:.0f}°  ·  Abstand {self.zoom:.2f}×")
            self._draw_cube(p)
        p.end()

    # ------------------------------------------------------------------ Ansichtswürfel (wie in CAD)
    CUBE_FACES = (  # Name, Normale (Welt), Ansicht (az, el) beim Klick
        ("Vorne", (0, -1, 0), (0.0, 5.0)), ("Hinten", (0, 1, 0), (180.0, 5.0)),
        ("Rechts", (1, 0, 0), (90.0, 5.0)), ("Links", (-1, 0, 0), (-90.0, 5.0)),
        ("Oben", (0, 0, 1), (None, 85.0)), ("Unten", (0, 0, -1), (None, 2.0)))

    def _cube_rect(self) -> QRectF:
        s = 96
        return QRectF(self.width() - s - 14, 14, s, s)

    def _cube_axes(self):
        d = np.array(view_direction(self.az, self.el))           # Teil -> Kamera
        right = np.cross(-d, (0.0, 0.0, 1.0))
        right /= np.linalg.norm(right)
        up = np.cross(right, -d)
        return d, right, up

    def _draw_cube(self, p: QPainter):
        R = self._cube_rect()
        c, sc = R.center(), R.width() * 0.27
        d, right, up = self._cube_axes()
        proj = lambda v: QPointF(c.x() + sc * float(np.dot(v, right)), c.y() - sc * float(np.dot(v, up)))
        self._cube_hits = []
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(20, 20, 26, 150))
        p.drawEllipse(c, R.width() / 2, R.width() / 2)
        faces = []
        for name, n, view in self.CUBE_FACES:
            n = np.array(n, float)
            vis = float(np.dot(n, d))
            if vis <= 0.02:
                continue
            a = np.array([1.0, 0, 0]) if abs(n[0]) < 0.5 else np.array([0, 1.0, 0])
            b = np.cross(n, a)
            corners = [n + sa * a + sb * b for sa, sb in ((1, 1), (-1, 1), (-1, -1), (1, -1))]
            faces.append((vis, name, QPolygonF([proj(v) for v in corners]), proj(n), view))
        f = QFont(self.font())
        f.setPointSizeF(7.5)
        f.setBold(True)
        p.setFont(f)
        hover = getattr(self, "_cube_hover", None)
        for vis, name, poly, mid, view in sorted(faces):
            col = QColor(155, 115, 248) if name == hover else QColor(70, 72, 86)
            col.setAlpha(235)
            p.setBrush(col)
            p.setPen(QPen(QColor(190, 190, 205, 200), 1))
            p.drawPolygon(poly)
            if vis > 0.35:
                p.setPen(QColor(235, 235, 245))
                p.drawText(QRectF(mid.x() - 30, mid.y() - 8, 60, 16), Qt.AlignCenter, name)
            self._cube_hits.append((poly, name, view))

    def _cube_face_at(self, pos):
        for poly, name, view in reversed(getattr(self, "_cube_hits", [])):      # vorderste zuerst
            if poly.containsPoint(pos, Qt.OddEvenFill):
                return name, view
        return None

    def _animate_to(self, az: float | None, el: float):
        """Weich in die gewählte Ansicht schwenken."""
        a0, e0 = self.az, self.el
        a1 = a0 if az is None else az
        da = ((a1 - a0 + 180.0) % 360.0) - 180.0
        steps = 12
        self._anim_i = 0
        if getattr(self, "_anim", None):
            self._anim.stop()
        self._anim = QTimer(self)

        def step():
            self._anim_i += 1
            t = self._anim_i / steps
            t = t * t * (3 - 2 * t)
            self.set_params(az=a0 + da * t, el=e0 + (el - e0) * t)
            if self._anim_i >= steps:
                self._anim.stop()
        self._anim.timeout.connect(step)
        self._anim.start(16)

    # ------------------------------------------------------------------ Maus
    def mousePressEvent(self, e):
        mod = e.modifiers()
        if e.button() == Qt.LeftButton and not self.message and self._cube_rect().contains(e.position()):
            self._cube_press = e.position()            # Würfel: Klick = Ansicht, Ziehen = drehen
        else:
            self._cube_press = None
        if e.button() in (Qt.MiddleButton, Qt.RightButton) or (e.button() == Qt.LeftButton and mod & Qt.ControlModifier):
            kind = "pan"
        elif e.button() == Qt.LeftButton and mod & Qt.ShiftModifier:
            kind = "yaw" if self.allow_yaw else "orbit"
        else:
            kind = "orbit"
        self._drag = (kind, e.position())

    def mouseMoveEvent(self, e):
        if not self._drag:
            hit = self._cube_face_at(e.position()) if not self.message else None
            name = hit[0] if hit else None
            if name != getattr(self, "_cube_hover", None):
                self._cube_hover = name
                self.setCursor(Qt.PointingHandCursor if name else Qt.ArrowCursor)
                self.update()
            return
        kind, p0 = self._drag
        d = e.position() - p0
        self._drag = (kind, e.position())
        if kind == "pan":
            r = self.frame_rect()
            self.set_params(pan_x=self.pan_x - d.x() / max(r.width(), 1),
                            pan_y=self.pan_y + d.y() / max(r.height(), 1))
        elif kind == "orbit":
            self.set_params(az=self.az - d.x() * 0.4, el=self.el + d.y() * 0.3)
        else:
            self.set_params(yaw=self.yaw + d.x() * 0.5)

    def mouseReleaseEvent(self, e):
        self._drag = None
        p0 = getattr(self, "_cube_press", None)
        self._cube_press = None
        if p0 is not None and (e.position() - p0).manhattanLength() < 4:
            hit = self._cube_face_at(e.position())
            if hit:
                self._animate_to(*hit[1])

    def wheelEvent(self, e):
        self.set_params(zoom=self.zoom * (0.92 if e.angleDelta().y() > 0 else 1 / 0.92))
