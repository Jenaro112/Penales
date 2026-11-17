# ============================================================
# FLAPPY BIRD - Controlado con la Nariz
# ============================================================
# El jugador controla un pájaro moviendo la cabeza arriba/abajo.
# La cámara en vivo se usa como fondo del juego.
# MediaPipe Face Mesh detecta la punta de la nariz (landmark 1)
# y la posición Y de la nariz controla la altura del pájaro.
#
# Arquitectura:
#   - Hilo de cámara: lee frames, detecta la nariz y prepara el fondo.
#   - Hilo principal: lógica + render a ritmo constante (con VSync).
#   Separar ambos es lo que hace que las tuberías se muevan fluidas:
#   si `camara.read()` y MediaPipe bloquean el bucle del juego, cada
#   frame dura distinto y las tuberías avanzan "a saltos".
#
# Uso:
#   python main.py            Jugar
#   python main.py --debug    Ver también los logs internos de SDL/MediaPipe
# ============================================================

import os
import sys

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def _ruta(*partes):
    """Construye una ruta absoluta relativa a la raíz del proyecto."""
    return os.path.join(_PROJECT_ROOT, *partes)


# ── LOGS DE LA TERMINAL ─────────────────────────────────────
# SDL, OpenCV, MediaPipe y TensorFlow Lite son librerías en C/C++ que
# escriben directo al descriptor 2 (stderr), salteándose Python. Para que
# la terminal quede limpia, ese descriptor se redirige a data/native.log,
# mientras que los errores de Python (tracebacks) siguen yendo a la terminal.
DEBUG = "--debug" in sys.argv or os.environ.get("FLAPPY_DEBUG") == "1"
LOG_NATIVO = _ruta("data", "native.log")

def _redirigir_logs_nativos():
    if DEBUG:
        return
    try:
        os.makedirs(os.path.dirname(LOG_NATIVO), exist_ok=True)
        fd_log = os.open(LOG_NATIVO, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        fd_terminal = os.dup(2)
        os.dup2(fd_log, 2)
        os.close(fd_log)
        sys.stderr = os.fdopen(fd_terminal, "w", buffering=1)
    except OSError:
        pass  # Si falla, simplemente se ven los logs como antes

_redirigir_logs_nativos()

os.environ.setdefault("GLOG_minloglevel", "3")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

def _c(codigo, txt):
    return f"\033[{codigo}m{txt}\033[0m" if _COLOR else txt

def log_titulo():
    print()
    print("  " + _c("1;33", "Flappy Bird") + _c("2", "  ·  control con la nariz"))
    print()

def log_ok(etiqueta, detalle=""):
    print(f"  {_c('32', '✓')} {etiqueta:<11}{_c('2', detalle)}", flush=True)

def log_info(etiqueta, detalle=""):
    print(f"  {_c('36', '•')} {etiqueta:<11}{_c('2', detalle)}", flush=True)

def log_aviso(msg):
    print(f"  {_c('33', '!')} {msg}", flush=True)

def log_error(msg, ayuda=None):
    print(f"  {_c('31', '✗')} {msg}", flush=True)
    if ayuda:
        print(f"    {_c('2', ayuda)}", flush=True)


import json
import math
import random
import threading
import time
from functools import lru_cache

try:
    import pygame            # Ventanas, gráficos, teclado
    import cv2               # Cámara y procesamiento de imágenes
    import mediapipe as mp   # Detección facial (Face Mesh)
except ImportError as e:
    log_error(f"Falta una dependencia: {e.name}",
              "Activá el entorno virtual:  source venv/bin/activate")
    sys.exit(1)


# ── CONFIGURACIÓN ───────────────────────────────────────────
ANCHO, ALTO = 1280, 720      # Resolución de la ventana
FPS_MAX     = 120            # Tope de FPS (con VSync manda el monitor)
DT_MAX      = 1 / 30         # Si un frame tarda mucho, no "teletransportar" nada

PIPE_MARGEN        = 60      # Altura mínima de cada tubería (arriba y abajo)
PASO_FISICA_PX     = 6       # Máximo que avanza una tubería por sub-paso de física
                             # (evita que, a mucha velocidad, una tubería "atraviese" al pájaro)
BIRD_X             = 250     # Posición X fija del pájaro
SUAVIDAD           = 0.3     # Suavizado del pájaro: 0 = lento, 1 = instantáneo
SENSIBILIDAD       = 1.4     # >1 = no hace falta mover tanto la cabeza
HITBOX_PAJARO      = 0.78    # Fracción del sprite que cuenta para colisiones
DETECCION_ANCHO    = 640     # Resolución a la que corre MediaPipe (más rápido)
ESPERA_REINICIO_MS = 400     # Tras perder, cuánto esperar antes de aceptar R/ESPACIO
FADE_GAME_OVER_MS  = 300     # Duración de la aparición de la pantalla de Game Over


# ── NIVELES ─────────────────────────────────────────────────
# Cada nivel empieza a partir de cierto puntaje. Los saltos entre niveles
# son cada vez más largos: llegar al máximo (180 puntos) es MUY difícil.
#   desde   puntaje con el que se entra al nivel
#   vel     velocidad de las tuberías al entrar al nivel (px/s). Dentro del
#           nivel sigue subiendo con CADA punto hasta la del nivel siguiente,
#           así la aceleración se siente todo el tiempo.
#   gap     hueco vertical entre la tubería de arriba y la de abajo (px)
#   sep     distancia horizontal entre un par de tuberías y el siguiente (px)
#   dmin    cambio de altura MÍNIMO del hueco entre tuberías seguidas (px)
#           → obliga a mover la cabeza: quedarse quieto no sirve
#   dmax    cambio de altura MÁXIMO (para que siempre sea alcanzable)
# Después del último nivel la dificultad se queda fija: se puede seguir
# jugando para siempre sin que nada se rompa.
NIVELES = [
    # desde  vel  gap  sep  dmin dmax
    (    0, 320, 250, 580,  60, 210),   # 1
    (    6, 380, 232, 550,  90, 250),   # 2
    (   14, 440, 216, 520, 115, 280),   # 3
    (   24, 500, 202, 495, 135, 300),   # 4
    (   36, 560, 190, 470, 150, 320),   # 5
    (   50, 620, 178, 450, 165, 335),   # 6
    (   66, 680, 168, 435, 175, 345),   # 7
    (   84, 740, 158, 420, 185, 355),   # 8
    (  104, 800, 150, 405, 192, 365),   # 9
    (  126, 850, 143, 395, 198, 370),   # 10
    (  150, 900, 137, 385, 204, 375),   # 11
    (  180, 950, 132, 375, 210, 380),   # 12 (máximo)
]
NIVEL_MAX = len(NIVELES)
ACELERACION_NIVEL = 2.0      # Qué tan rápido se ajusta la velocidad al cambiar de nivel (1/s)


# ── MEDIAPIPE (detecta versión nueva o antigua) ─────────────
MEDIAPIPE_NUEVO = not hasattr(mp, "solutions")

def crear_detector():
    if MEDIAPIPE_NUEVO:
        import urllib.request
        from mediapipe.tasks import python as mp_tasks
        from mediapipe.tasks.python import vision as mp_vision
        from mediapipe.tasks.python.vision import FaceLandmarkerOptions, RunningMode

        model_path = _ruta("models", "face_landmarker.task")
        model_url = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
                     "face_landmarker/float16/1/face_landmarker.task")
        if not os.path.exists(model_path):
            log_info("Modelo", "descargando face_landmarker.task...")
            try:
                urllib.request.urlretrieve(model_url, model_path)
            except Exception as e:
                log_error("No se pudo descargar el modelo de MediaPipe", str(e))
                sys.exit(1)

        opts = FaceLandmarkerOptions(
            base_options=mp_tasks.BaseOptions(model_asset_path=model_path),
            running_mode=RunningMode.VIDEO,
            num_faces=1,
        )
        return mp_vision.FaceLandmarker.create_from_options(opts)
    return mp.solutions.face_mesh.FaceMesh(refine_landmarks=True, max_num_faces=1)


# ── CÁMARA ──────────────────────────────────────────────────
def abrir_camara():
    """Busca una cámara que entregue imagen real (no negra)."""
    backend = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_ANY
    # En Mac la webcam integrada suele quedar en 1 o 2 cuando
    # Continuity Camera del iPhone ocupa el 0.
    for idx in [1, 2, 0, 3]:
        cap = cv2.VideoCapture(idx, backend)
        if not cap.isOpened():
            cap.release()
            continue
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, ANCHO)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, ALTO)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # Siempre el frame más reciente
        for _ in range(5):                   # Calentamiento
            cap.read()
        ok, frame = cap.read()
        if ok and frame is not None and frame.size and frame.any():
            h, w = frame.shape[:2]
            log_ok("Cámara", f"índice {idx} · {w}×{h}")
            return cap
        cap.release()
    return None


class HiloCamara(threading.Thread):
    """
    Lee la cámara y corre MediaPipe en segundo plano.
    El juego solo consulta el último resultado, nunca espera.
    """

    def __init__(self, cap, detector):
        super().__init__(daemon=True)
        self.cap = cap
        self.detector = detector
        self.lock = threading.Lock()
        self.activo = True
        self.fondo = None             # Último frame RGB (ANCHO x ALTO)
        self.frame_id = 0             # Cambia cada vez que llega un frame nuevo
        self.nariz_y = None           # Y normalizada (0 arriba, 1 abajo)
        self.ultima_deteccion = 0.0   # time.monotonic() de la última cara vista

    def run(self):
        t0 = time.monotonic()
        ultimo_ts = -1
        error_avisado = False
        while self.activo:
            ok, frame = self.cap.read()
            if not ok or frame is None:
                time.sleep(0.01)
                continue

            frame = cv2.flip(frame, 1)                         # Efecto espejo
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w = rgb.shape[:2]

            # Detección sobre una versión chica (las coordenadas son normalizadas)
            esc = DETECCION_ANCHO / w
            chico = cv2.resize(rgb, (DETECCION_ANCHO, int(h * esc))) if esc < 1 else rgb
            nariz = None
            try:
                if MEDIAPIPE_NUEVO:
                    # Timestamp real y estrictamente creciente (lo exige MediaPipe)
                    ts = max(int((time.monotonic() - t0) * 1000), ultimo_ts + 1)
                    ultimo_ts = ts
                    img = mp.Image(image_format=mp.ImageFormat.SRGB, data=chico)
                    res = self.detector.detect_for_video(img, ts)
                    if res.face_landmarks:
                        nariz = res.face_landmarks[0][1].y
                else:
                    res = self.detector.process(chico)
                    if res.multi_face_landmarks:
                        nariz = res.multi_face_landmarks[0].landmark[1].y
            except Exception as e:
                if not error_avisado:  # Avisar una sola vez, no en cada frame
                    log_aviso(f"Error en la detección facial: {e}")
                    error_avisado = True

            fondo = rgb if (w, h) == (ANCHO, ALTO) else cv2.resize(rgb, (ANCHO, ALTO))

            with self.lock:
                self.fondo = fondo
                self.frame_id += 1
                if nariz is not None:
                    self.nariz_y = nariz
                    self.ultima_deteccion = time.monotonic()

    def leer(self):
        with self.lock:
            return self.fondo, self.frame_id, self.nariz_y, self.ultima_deteccion

    def detener(self):
        self.activo = False
        self.join(timeout=1.0)
        self.cap.release()
        if hasattr(self.detector, "close"):
            try:
                self.detector.close()
            except Exception:
                pass


# ── PYGAME ──────────────────────────────────────────────────
pygame.init()

def crear_ventana():
    """Intenta abrir la ventana con VSync (evita el 'tearing' / imagen cortada)."""
    try:
        return pygame.display.set_mode((ANCHO, ALTO), pygame.SCALED, vsync=1), True
    except pygame.error:
        return pygame.display.set_mode((ANCHO, ALTO)), False

pantalla, vsync_ok = crear_ventana()
pygame.display.set_caption("Flappy Bird - Control con la Nariz")
reloj = pygame.time.Clock()

# Paleta
BLANCO      = (255, 255, 255)
NEGRO       = (0, 0, 0)
CREMA       = (245, 230, 200)
DORADO      = (255, 204, 64)
GRIS_LABEL  = (170, 178, 196)
ROJO        = (255, 92, 92)
TECLA       = (244, 244, 248)
TECLA_BORDE = (150, 152, 166)
TECLA_TEXTO = (32, 34, 44)
PANEL_FONDO = (14, 17, 28, 175)
PANEL_BORDE = (255, 255, 255, 40)

# Fuentes del sistema, de la más linda a la más básica (SysFont prueba en orden)
FUENTES_UI = "sfcompactrounded,arialrounded,avenirnext,helveticaneue,arial"

@lru_cache(maxsize=None)
def fuente(tam, negrita=True):
    try:
        return pygame.font.SysFont(FUENTES_UI, tam, bold=negrita)
    except Exception:
        return pygame.font.Font(None, tam)

@lru_cache(maxsize=512)
def texto(txt, tam, color, negrita=True):
    """Renderiza y cachea texto: solo se vuelve a dibujar si cambia el valor."""
    return fuente(tam, negrita).render(txt, True, color)

@lru_cache(maxsize=64)
def panel(w, h, radio=18, fondo=PANEL_FONDO, borde=PANEL_BORDE):
    """Rectángulo redondeado semitransparente (cacheado por tamaño)."""
    s = pygame.Surface((w, h), pygame.SRCALPHA)
    pygame.draw.rect(s, fondo, s.get_rect(), border_radius=radio)
    pygame.draw.rect(s, borde, s.get_rect(), width=2, border_radius=radio)
    return s


# ── TEXTURAS ────────────────────────────────────────────────
def cargar_img(nombre, escala=None, suave=True):
    try:
        img = pygame.image.load(_ruta("assets", nombre)).convert_alpha()
    except (pygame.error, FileNotFoundError):
        return None
    if escala:
        tam = (round(img.get_width() * escala), round(img.get_height() * escala))
        img = pygame.transform.smoothscale(img, tam) if suave else pygame.transform.scale(img, tam)
    return img

# --- Tubería ---
ESCALA_PIPE = 2.0
pipe_src = cargar_img("pipe-green.png", ESCALA_PIPE)
if pipe_src:
    PIPE_ANCHO = pipe_src.get_width()
    PIPE_ALTO  = pipe_src.get_height()
    CAP_ALTO   = int(26 * ESCALA_PIPE)       # El cabezal ocupa ~26px en el original
    pipe_body_h = PIPE_ALTO - CAP_ALTO
    pipe_cap  = pipe_src.subsurface(0, 0, PIPE_ANCHO, CAP_ALTO).copy()
    pipe_body = pipe_src.subsurface(0, CAP_ALTO, PIPE_ANCHO, pipe_body_h).copy()
    pipe_cap_inv  = pygame.transform.flip(pipe_cap, False, True)
    pipe_body_inv = pygame.transform.flip(pipe_body, False, True)
else:
    PIPE_ANCHO, CAP_ALTO = 104, 52
    pipe_cap = None

# --- Pájaro ---
ESCALA_PAJARO = 2.2
bird_imgs = {
    "up":   cargar_img("yellowbird-upflap.png", ESCALA_PAJARO),
    "mid":  cargar_img("yellowbird-midflap.png", ESCALA_PAJARO),
    "down": cargar_img("yellowbird-downflap.png", ESCALA_PAJARO),
}
bird_ok = all(bird_imgs.values())
if bird_ok:
    BIRD_W, BIRD_H = bird_imgs["mid"].get_size()
else:
    BIRD_W, BIRD_H = 40, 32
BIRD_RADIO = min(BIRD_W, BIRD_H) // 2   # Solo para el dibujo de respaldo

# --- Base / suelo ---
base_img = cargar_img("base.png")
if base_img:
    BASE_ALTO = base_img.get_height()
    base_img = pygame.transform.scale(base_img, (ANCHO, BASE_ALTO))
else:
    BASE_ALTO = 80
SUELO_Y = ALTO - BASE_ALTO

# --- Menú y Game Over ---
menu_img = cargar_img("Menu.png")
if menu_img:
    menu_img = pygame.transform.smoothscale(menu_img, (ANCHO, ALTO))
gameover_img = cargar_img("gameover.png", 2.0, suave=False)

overlay_go = pygame.Surface((ANCHO, ALTO), pygame.SRCALPHA)
overlay_go.fill((0, 0, 0, 165))


# ── HIGH SCORE ──────────────────────────────────────────────
ARCHIVO_RECORD = _ruta("data", "high_score.json")

def cargar_high_score():
    try:
        with open(ARCHIVO_RECORD) as f:
            return int(json.load(f).get("high_score", 0))
    except (OSError, ValueError, AttributeError):
        return 0

def guardar_high_score(valor):
    try:
        os.makedirs(os.path.dirname(ARCHIVO_RECORD), exist_ok=True)
        with open(ARCHIVO_RECORD, "w") as f:
            json.dump({"high_score": valor}, f)
    except OSError as e:
        log_aviso(f"No se pudo guardar el récord: {e}")


# ── ESTADO DEL JUEGO ────────────────────────────────────────
pajarito_y     = ALTO / 2
pajarito_flap  = "mid"
score          = 0
high_score     = cargar_high_score()
record_previo  = high_score   # Récord al empezar la partida (para "¡nuevo récord!")
tiempo_juego   = 0.0          # Segundos jugados (solo avanza jugando)
nivel          = 1
vel_pipes      = NIVELES[0][0]   # Velocidad actual (se acerca suave a la del nivel)
pipes          = []
estado         = "menu"       # "menu" | "jugando" | "game_over"
game_over_ms   = 0
pantalla_go    = None         # Capa pre-armada de la pantalla de Game Over
partidas       = 0
nose_y_norm    = 0.5
cam_surf       = None
cam_frame_id   = -1


# ── NIVELES ─────────────────────────────────────────────────
def params_nivel(n):
    """(vel, gap, sep, dmin, dmax) del nivel n. Pasado el último, queda en el máximo."""
    return NIVELES[min(max(n, 1), NIVEL_MAX) - 1][1:]


def nivel_para_score(puntos):
    return sum(1 for desde, *_ in NIVELES if puntos >= desde)


def velocidad_para_score(puntos):
    """Velocidad que sube con cada punto: interpola entre este nivel y el siguiente."""
    n = nivel_para_score(puntos)
    if n >= NIVEL_MAX:
        return NIVELES[-1][1]
    desde, vel = NIVELES[n - 1][:2]
    desde_sig, vel_sig = NIVELES[n][:2]
    t = (puntos - desde) / (desde_sig - desde)
    return vel + (vel_sig - vel) * t


# ── TUBERÍAS ────────────────────────────────────────────────
# Reglas que garantizan que nunca se "rompa" nada:
#   1. Cada tubería nueva aparece SIEMPRE fuera de la pantalla, a la derecha
#      (x >= ANCHO), a una distancia fija en píxeles de la anterior.
#   2. El hueco siempre queda dentro de la pantalla, con PIPE_MARGEN de
#      tubería visible arriba y abajo.
#   3. La altura del hueco cambia entre `dmin` y `dmax` px respecto de la
#      tubería anterior: siempre hay que moverse, pero siempre se llega.
#      La altura se elige al azar de forma PAREJA dentro de los valores
#      permitidos (no se "recorta" contra los bordes, que hacía que casi
#      todas las tuberías quedaran a las mismas dos alturas).
#   4. La física avanza en sub-pasos de PASO_FISICA_PX, así ninguna tubería
#      puede atravesar al pájaro sin detectar el choque.

def elegir_centro(anterior, lo, hi, dmin, dmax):
    """Altura del centro del hueco, a distancia [dmin, dmax] de la anterior."""
    if anterior is None:
        return random.uniform(lo, hi)
    anterior = min(max(anterior, lo), hi)
    # Dos intervalos posibles: más arriba o más abajo que la anterior
    opciones = []
    arriba = (max(lo, anterior - dmax), anterior - dmin)
    abajo = (anterior + dmin, min(hi, anterior + dmax))
    for a, b in (arriba, abajo):
        if b >= a:
            opciones.append((a, b))
    if not opciones:
        # Ni para arriba ni para abajo entra dmin: ir al borde más lejano
        return lo if anterior - lo > hi - anterior else hi
    # Elegir intervalo proporcional a su largo → distribución pareja
    largos = [b - a for a, b in opciones]
    total = sum(largos)
    r = random.uniform(0, total) if total > 0 else 0
    for (a, b), largo in zip(opciones, largos):
        if r <= largo:
            return a + r
        r -= largo
    return opciones[-1][1]


def generar_pipe(x, centro_anterior=None):
    """Crea un par de tuberías (con sus superficies pre-renderizadas) en x."""
    _, gap, _, dmin, dmax = params_nivel(nivel)
    lo = PIPE_MARGEN + gap / 2
    hi = SUELO_Y - PIPE_MARGEN - gap / 2
    centro = elegir_centro(centro_anterior, lo, hi, dmin, dmax)

    th = round(centro - gap / 2)            # Alto de la tubería de arriba
    pipe = {"x": float(x), "top_h": th, "gap": gap, "centro": centro, "paso": False}

    if pipe_cap:
        bot_h = SUELO_Y - (th + gap)
        bot_h = SUELO_Y - (th + gap)

        top = pygame.Surface((PIPE_ANCHO, th), pygame.SRCALPHA)
        top.blit(pygame.transform.scale(pipe_body_inv, (PIPE_ANCHO, th - CAP_ALTO)), (0, 0))
        top.blit(pipe_cap_inv, (0, th - CAP_ALTO))

        bot = pygame.Surface((PIPE_ANCHO, bot_h), pygame.SRCALPHA)
        bot.blit(pygame.transform.scale(pipe_body, (PIPE_ANCHO, bot_h - CAP_ALTO)), (0, CAP_ALTO))
        bot.blit(pipe_cap, (0, 0))

        pipe["top_img"] = top.convert_alpha()
        pipe["bot_img"] = bot.convert_alpha()
    return pipe


def dibujar_pipe(sup, pipe):
    px = round(pipe["x"])
    th = pipe["top_h"]
    gap_y = th + pipe["gap"]
    if "top_img" in pipe:
        sup.blit(pipe["top_img"], (px, 0))
        sup.blit(pipe["bot_img"], (px, gap_y))
    else:
        pygame.draw.rect(sup, (34, 139, 34), (px, 0, PIPE_ANCHO, th))
        pygame.draw.rect(sup, (20, 100, 20), (px - 4, th - 30, PIPE_ANCHO + 8, 30))
        pygame.draw.rect(sup, (34, 139, 34), (px, gap_y, PIPE_ANCHO, SUELO_Y - gap_y))
        pygame.draw.rect(sup, (20, 100, 20), (px - 4, gap_y, PIPE_ANCHO + 8, 30))


def hitbox_pajaro():
    w = BIRD_W * HITBOX_PAJARO
    h = BIRD_H * HITBOX_PAJARO
    return pygame.Rect(round(BIRD_X - w / 2), round(pajarito_y - h / 2), round(w), round(h))


def choca_con(pipe, caja):
    # Primero en X (sin redondear), después si el pájaro está fuera del hueco
    if caja.right <= pipe["x"] or caja.left >= pipe["x"] + PIPE_ANCHO:
        return False
    return caja.top < pipe["top_h"] or caja.bottom > pipe["top_h"] + pipe["gap"]


def asegurar_tuberias():
    """Agrega tuberías a la derecha hasta cubrir la pantalla + una de reserva."""
    sep = params_nivel(nivel)[2]
    while not pipes or pipes[-1]["x"] < ANCHO + PIPE_ANCHO:
        if pipes:
            ultimo = pipes[-1]
            x = max(ultimo["x"] + sep, float(ANCHO))   # Nunca dentro de la pantalla
            pipes.append(generar_pipe(x, ultimo["centro"]))
        else:
            pipes.append(generar_pipe(ANCHO))


# ── DIBUJO ──────────────────────────────────────────────────
def formato_tiempo(seg):
    seg = int(seg)
    return f"{seg // 60}:{seg % 60:02d}"



def es_nuevo_record():
    return score > record_previo and score > 0


def dibujar_pajarito(sup, x, y, flap):
    if bird_ok:
        img = bird_imgs.get(flap, bird_imgs["mid"])
        sup.blit(img, img.get_rect(center=(x, y)))
    else:
        pygame.draw.circle(sup, DORADO, (x, y), BIRD_RADIO)
        pygame.draw.circle(sup, NEGRO, (x, y), BIRD_RADIO, 2)
        pygame.draw.circle(sup, NEGRO, (x + 6, y - 4), 4)
        pygame.draw.polygon(sup, (255, 140, 0), [
            (x + BIRD_RADIO, y), (x + BIRD_RADIO + 14, y - 2), (x + BIRD_RADIO + 14, y + 6)])


def dibujar_numero(sup, valor, centro_x, y):
    """Puntaje grande con sombra, para que se lea sobre cualquier fondo."""
    sombra = texto(str(valor), 84, (20, 22, 32))
    txt = texto(str(valor), 84, BLANCO)
    x = centro_x - txt.get_width() // 2
    sup.blit(sombra, (x + 3, y + 4))
    sup.blit(txt, (x, y))


def dibujar_stats(sup, rect, stats, tam_valor=34, tam_label=15):
    """
    Dibuja columnas "ETIQUETA / valor" separadas por líneas finas.
    stats = [(etiqueta, valor, color), ...]
    """
    sup.blit(panel(rect.w, rect.h), rect.topleft)
    col_w = rect.w / len(stats)
    for i, (etiqueta, valor, color) in enumerate(stats):
        cx = round(rect.x + col_w * (i + 0.5))
        lab = texto(etiqueta, tam_label, GRIS_LABEL)
        val = texto(valor, tam_valor, color)
        alto_total = lab.get_height() + val.get_height() - 4
        y0 = rect.centery - alto_total // 2
        sup.blit(lab, lab.get_rect(midtop=(cx, y0)))
        sup.blit(val, val.get_rect(midtop=(cx, y0 + lab.get_height() - 4)))
        if i > 0:
            lx = round(rect.x + col_w * i)
            pygame.draw.line(sup, (70, 74, 88), (lx, rect.y + 16), (lx, rect.bottom - 16), 1)


def dibujar_hud(sup):
    # Puntaje grande arriba al centro
    dibujar_numero(sup, score, ANCHO // 2, 10)

    # Tablero: tiempo, nivel y récord
    record = max(high_score, score)
    color_record = DORADO if es_nuevo_record() else BLANCO
    dibujar_stats(sup, pygame.Rect(18, 18, 330, 78), [
        ("TIEMPO", formato_tiempo(tiempo_juego), BLANCO),
        ("NIVEL", str(nivel) if nivel < NIVEL_MAX else "MÁX", BLANCO),
        ("RÉCORD", str(record), color_record),
    ])
    if es_nuevo_record():
        etiqueta = texto("¡NUEVO RÉCORD!", 16, DORADO)
        sup.blit(etiqueta, etiqueta.get_rect(midtop=(18 + 330 * 5 // 6, 102)))


def dibujar_aviso_cara(sup):
    msg = texto("No se detecta tu cara · acercate a la cámara", 22, BLANCO)
    w, h = msg.get_width() + 44, 48
    r = pygame.Rect(0, 0, w, h)
    r.midbottom = (ANCHO // 2, SUELO_Y - 20)
    sup.blit(panel(w, h, radio=h // 2, fondo=(150, 30, 40, 200), borde=(255, 255, 255, 60)), r)
    sup.blit(msg, msg.get_rect(center=r.center))


def dibujar_tecla(sup, etiqueta, x, cy):
    """Dibuja una tecla estilo 'keycap'. Devuelve la x donde termina."""
    txt = texto(etiqueta, 18, TECLA_TEXTO)
    w, h = max(txt.get_width() + 24, 38), 36
    r = pygame.Rect(x, cy - h // 2, w, h)
    pygame.draw.rect(sup, TECLA_BORDE, r.move(0, 3), border_radius=8)   # Sombra/canto
    pygame.draw.rect(sup, TECLA, r, border_radius=8)
    sup.blit(txt, txt.get_rect(center=r.center))
    return r.right


def armar_pantalla_game_over():
    """Arma una vez la capa de Game Over (los valores ya no cambian)."""
    capa = pygame.Surface((ANCHO, ALTO), pygame.SRCALPHA)
    cx = ANCHO // 2

    # Título
    if gameover_img:
        titulo = gameover_img
    else:
        titulo = texto("GAME OVER", 64, ROJO)
    capa.blit(titulo, titulo.get_rect(midbottom=(cx, ALTO // 2 - 120)))

    # Tarjeta con resultados
    tarjeta = pygame.Rect(0, 0, 520, 150)
    tarjeta.midtop = (cx, ALTO // 2 - 95)
    dibujar_stats(capa, tarjeta, [
        ("PUNTOS", str(score), BLANCO),
        ("RÉCORD", str(high_score), DORADO if es_nuevo_record() else BLANCO),
        ("TIEMPO", formato_tiempo(tiempo_juego), BLANCO),
    ], tam_valor=56, tam_label=17)

    if es_nuevo_record():
        badge_txt = texto("★  ¡NUEVO RÉCORD!  ★", 18, (60, 40, 0))
        bw, bh = badge_txt.get_width() + 32, 34
        badge = pygame.Rect(0, 0, bw, bh)
        badge.center = (cx, tarjeta.top)
        pygame.draw.rect(capa, DORADO, badge, border_radius=bh // 2)
        capa.blit(badge_txt, badge_txt.get_rect(center=badge.center))

    # Controles: [R] [ESPACIO] Jugar otra vez     [ESC] Salir
    fila_y = tarjeta.bottom + 60
    partes = [("tecla", "R"), ("txt", "o"), ("tecla", "ESPACIO"), ("txt", "jugar otra vez"),
              ("sep", None), ("tecla", "ESC"), ("txt", "salir")]

    def ancho(tipo, valor):
        if tipo == "tecla":
            return max(texto(valor, 18, TECLA_TEXTO).get_width() + 24, 38)
        if tipo == "txt":
            return texto(valor, 20, BLANCO, False).get_width()
        return 36

    espacio = 10
    total = sum(ancho(t, v) for t, v in partes) + espacio * (len(partes) - 1)
    x = cx - total // 2
    for tipo, valor in partes:
        if tipo == "tecla":
            dibujar_tecla(capa, valor, x, fila_y)
        elif tipo == "txt":
            t = texto(valor, 20, BLANCO, False)
            capa.blit(t, t.get_rect(midleft=(x, fila_y)))
        x += ancho(tipo, valor) + espacio
    return capa


def dibujar_game_over(sup):
    t = min(1.0, (pygame.time.get_ticks() - game_over_ms) / FADE_GAME_OVER_MS)
    t = 1 - (1 - t) ** 3   # Ease-out: arranca rápido y frena suave
    overlay_go.set_alpha(round(255 * t))
    sup.blit(overlay_go, (0, 0))
    if pantalla_go:
        pantalla_go.set_alpha(round(255 * t))
        sup.blit(pantalla_go, (0, round(16 * (1 - t))))   # Sube un poquito al aparecer


def texto_centrado(sup, txt, tam, color, cy):
    r = texto(txt, tam, color)
    sup.blit(r, r.get_rect(center=(ANCHO // 2, cy)))


# ── LÓGICA ──────────────────────────────────────────────────
def actualizar_record():
    global high_score
    if score > high_score:
        high_score = score
        guardar_high_score(high_score)


def reiniciar():
    global pajarito_y, pajarito_flap, score, tiempo_juego, vel_pipes
    global nivel, estado, record_previo
    actualizar_record()
    record_previo = high_score
    pajarito_y = nose_y_a_pantalla(nose_y_norm)  # Arranca donde está tu nariz
    pajarito_flap = "mid"
    score = 0
    tiempo_juego = 0.0
    nivel = 1
    vel_pipes = params_nivel(1)[0]
    pipes.clear()
    asegurar_tuberias()
    estado = "jugando"


def perder():
    global estado, game_over_ms, pantalla_go, partidas
    estado = "game_over"
    game_over_ms = pygame.time.get_ticks()
    actualizar_record()
    pantalla_go = armar_pantalla_game_over()

    partidas += 1
    detalle = f"{score} pts · {formato_tiempo(tiempo_juego)}"
    if es_nuevo_record():
        detalle += "  " + _c("1;33", "★ nuevo récord")
    log_info(f"Partida {partidas}", detalle)


def nose_y_a_pantalla(n):
    """Mapea la nariz (0-1) a la pantalla, amplificando alrededor del centro."""
    n = 0.5 + (n - 0.5) * SENSIBILIDAD
    return min(max(n, 0.0), 1.0) * ALTO


def paso_fisica(dt):
    """Un sub-paso de física. Devuelve False si el jugador perdió."""
    global pajarito_y, score, nivel

    # Pájaro: sigue a la nariz con suavizado independiente del framerate
    diff = nose_y_a_pantalla(nose_y_norm) - pajarito_y
    pajarito_y += diff * (1.0 - (1.0 - SUAVIDAD) ** (dt * 60.0))

    # Tuberías: todas se mueven lo mismo, así se ven sincronizadas
    dx = vel_pipes * dt
    for pipe in pipes:
        pipe["x"] -= dx
    while pipes and pipes[0]["x"] + PIPE_ANCHO < 0:   # Salió por la izquierda
        pipes.pop(0)
    asegurar_tuberias()

    caja = hitbox_pajaro()
    for pipe in pipes:
        if pipe["x"] > caja.right:
            break                     # Las demás están todavía más a la derecha
        if choca_con(pipe, caja):
            return False
        if not pipe["paso"] and pipe["x"] + PIPE_ANCHO < caja.left:
            pipe["paso"] = True       # Cada tubería suma UNA sola vez
            score += 1
            nivel = nivel_para_score(score)

    return 0 <= caja.top and caja.bottom <= SUELO_Y


def actualizar_juego(dt):
    global vel_pipes, tiempo_juego, pajarito_flap

    tiempo_juego += dt
    y_antes = pajarito_y

    # La velocidad se acerca suavemente a la del nivel (sin tirones)
    vel_objetivo = velocidad_para_score(score)
    vel_pipes += (vel_objetivo - vel_pipes) * min(1.0, ACELERACION_NIVEL * dt)

    # Dividimos el frame en sub-pasos para que nada se mueva más de
    # PASO_FISICA_PX de una vez (a mucha velocidad no se saltea choques).
    pasos = max(1, math.ceil(vel_pipes * dt / PASO_FISICA_PX))
    for _ in range(pasos):
        if not paso_fisica(dt / pasos):
            perder()
            return

    mov = pajarito_y - y_antes
    pajarito_flap = "up" if mov < -1 else "down" if mov > 1 else "mid"


def salir(hilo):
    actualizar_record()
    hilo.detener()
    pygame.quit()
    print()
    if partidas:
        print(f"  {_c('2', 'Récord:')} {_c('1;33', str(high_score))}  {_c('2', '· ¡hasta la próxima!')}")
    else:
        print(f"  {_c('2', '¡Hasta la próxima!')}")
    print()
    sys.exit()


# ── PROGRAMA PRINCIPAL ──────────────────────────────────────
def main():
    global nose_y_norm, cam_surf, cam_frame_id

    log_titulo()

    camara = abrir_camara()
    if camara is None:
        log_error("No se encontró ninguna cámara disponible",
                  "En macOS: Configuración del Sistema → Privacidad → Cámara → habilitá tu Terminal")
        pygame.quit()
        sys.exit(1)

    detector = crear_detector()
    log_ok("Detector", f"MediaPipe {getattr(mp, '__version__', '')}".strip())
    log_ok("Ventana", f"{ANCHO}×{ALTO}" + (" · VSync" if vsync_ok else " · sin VSync"))
    log_ok("Récord", str(high_score))
    print()
    print(f"  {_c('1;32', '▶ ¡A jugar!')}  {_c('2', 'cualquier tecla para empezar · ESC para salir')}")
    if not DEBUG:
        print(f"  {_c('2', 'Logs internos en data/native.log  (python main.py --debug para verlos acá)')}")
    print(flush=True)

    hilo = HiloCamara(camara, detector)
    hilo.start()

    try:
        bucle(hilo)
    except KeyboardInterrupt:
        salir(hilo)


def bucle(hilo):
    global nose_y_norm, cam_surf, cam_frame_id

    while True:
        dt = min(reloj.tick(FPS_MAX) / 1000.0, DT_MAX)

        # ─── EVENTOS ────────────────────────────────────────
        for evento in pygame.event.get():
            if evento.type == pygame.QUIT:
                salir(hilo)
            if evento.type == pygame.KEYDOWN:
                if evento.key == pygame.K_ESCAPE:
                    salir(hilo)
                if estado == "menu":
                    reiniciar()
                elif estado == "game_over" and evento.key in (pygame.K_r, pygame.K_SPACE):
                    # Pequeña espera para no reiniciar sin querer
                    if pygame.time.get_ticks() - game_over_ms > ESPERA_REINICIO_MS:
                        reiniciar()

        # ─── CÁMARA (no bloquea) ────────────────────────────
        fondo, frame_id, nariz, ultima_det = hilo.leer()
        if nariz is not None:
            nose_y_norm = nariz
        if frame_id != cam_frame_id and fondo is not None:
            cam_frame_id = frame_id
            cam_surf = pygame.image.frombuffer(fondo.tobytes(), (ANCHO, ALTO), "RGB").convert()
        cara_perdida = time.monotonic() - ultima_det > 1.0

        # ─── LÓGICA ─────────────────────────────────────────
        if estado == "jugando":
            actualizar_juego(dt)

        # ─── RENDER ─────────────────────────────────────────
        if cam_surf:
            pantalla.blit(cam_surf, (0, 0))
        else:
            pantalla.fill((50, 50, 80))

        if estado == "menu":
            if menu_img:
                pantalla.blit(menu_img, (0, 0))
            else:
                pantalla.fill(CREMA)
                texto_centrado(pantalla, "Presioná cualquier tecla para jugar", 32, NEGRO, ALTO // 2)
        else:
            for pipe in pipes:
                dibujar_pipe(pantalla, pipe)
            if base_img:
                pantalla.blit(base_img, (0, SUELO_Y))
            else:
                pygame.draw.rect(pantalla, (100, 180, 50), (0, SUELO_Y, ANCHO, BASE_ALTO))
            dibujar_pajarito(pantalla, BIRD_X, round(pajarito_y), pajarito_flap)

            if estado == "jugando":
                dibujar_hud(pantalla)
                if cara_perdida:
                    dibujar_aviso_cara(pantalla)
            else:
                dibujar_game_over(pantalla)

        pygame.display.flip()


if __name__ == "__main__":
    main()
