import pygame
import math
import random
import os
import sys
import uuid
import datetime
import time
import json
import urllib.request
import threading
from pathlib import Path
from collections import defaultdict, deque

# =====================================================================
# КОНФИГУРАЦИЯ
# =====================================================================
LOGICAL_WIDTH = 1600
LOGICAL_HEIGHT = 900
ARENA_WIDTH, ARENA_HEIGHT = 800, 800
FPS = 60
# Имя brain-файла. Реальный путь будет установлен ниже после get_app_data_dir().
_BRAIN_FILENAME = "boss_brain_v52_vector_urgency.json"

# Web-app endpoint, в который отправляются результаты раунда.
# Apps Script делает appendRow в Google Sheets. При ошибке/таймауте
# падаем на локальный CSV.
GOOGLE_WEBAPP_URL = (
    "https://script.google.com/macros/s/"
    "AKfycbyX2xEHuwbN0YaNBvQ3wJ9aNqD6SQvYO7A5JuJMQqTqZ1euLW7jB1ZB0qwrWElvk_AUeA/exec"
)
GOOGLE_TIMEOUT_SEC = 7


# =====================================================================
# ХРАНИЛИЩЕ ДАННЫХ ИГРОКА (профиль, brain, статистика)
# =====================================================================
def get_app_data_dir():
    """Папка, куда складываются профиль, brain и резервный CSV.

    Windows : %APPDATA%/BossFight
    macOS   : ~/Library/Application Support/BossFight
    Linux   : ~/.local/share/BossFight (или $XDG_DATA_HOME/BossFight)
    Fallback: ~/.boss_fight
    """
    try:
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA")
            if base:
                return Path(base) / "BossFight"
        elif sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "BossFight"
        else:
            xdg = os.environ.get("XDG_DATA_HOME")
            if xdg:
                return Path(xdg) / "BossFight"
            return Path.home() / ".local" / "share" / "BossFight"
    except Exception:
        pass
    return Path.home() / ".boss_fight"


APP_DATA_DIR = get_app_data_dir()
PROFILE_FILE = APP_DATA_DIR / "profile.json"
# Полный путь к brain JSON — лежит в той же папке, что и профиль.
# Это важно для .exe: когда игра запущена откуда угодно, данные всё равно
# попадают в одно и то же стандартное место.
BRAIN_FILE = str(APP_DATA_DIR / _BRAIN_FILENAME)
try:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


# =====================================================================
# ПРОФИЛЬ ИГРОКА
# =====================================================================
class PlayerProfile:
    """Анкетные данные участника эксперимента.

    Сохраняется в %APPDATA%/BossFight/profile.json. Один раз заполняется
    при первом запуске и затем переиспользуется. Можно "сменить профиль"
    из главного меню — это удалит файл и при следующем запуске игры
    появится повторная анкета.
    """

    DEFAULTS = {
        "player_uuid": "",
        "nickname": "",
        "age": 0,
        "gender": "не указан",
        "game_experience": "средне",
        "consent": False,
        "session_count": 0,
        "first_session": "",
        "last_session": "",
    }

    def __init__(self, data=None):
        merged = dict(self.DEFAULTS)
        if data:
            merged.update(data)
        self.data = merged

    # ---- свойства для удобного чтения ----
    @property
    def uuid(self):
        return self.data.get("player_uuid", "")

    @property
    def nickname(self):
        return self.data.get("nickname", "")

    @property
    def is_valid(self):
        """Профиль считается валидным, если есть UUID, ник и согласие."""
        return bool(self.uuid) and bool(self.nickname) and bool(self.data.get("consent"))

    # ---- I/O ----
    @classmethod
    def load(cls):
        """Загружает профиль из файла. Если файла нет — возвращает пустой
        невалидный объект (нужно показывать анкету)."""
        try:
            if PROFILE_FILE.exists():
                with open(PROFILE_FILE, "r", encoding="utf-8") as f:
                    return cls(json.load(f))
        except Exception:
            pass
        return cls()

    def save(self):
        try:
            APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(PROFILE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[profile.save] FAILED: {e}")

    @staticmethod
    def delete_file():
        """Удаляет файл профиля (для кнопки 'Сменить профиль')."""
        try:
            if PROFILE_FILE.exists():
                PROFILE_FILE.unlink()
        except Exception:
            pass

    # ---- бизнес-логика ----
    def initialize_new(self, nickname, age, gender, experience, consent):
        """Заполняет анкету как новый игрок."""
        self.data["player_uuid"] = str(uuid.uuid4())
        self.data["nickname"] = nickname
        self.data["age"] = int(age) if age else 0
        self.data["gender"] = gender
        self.data["game_experience"] = experience
        self.data["consent"] = bool(consent)
        self.data["session_count"] = 0
        self.data["first_session"] = datetime.datetime.now().isoformat(timespec="seconds")
        self.data["last_session"] = self.data["first_session"]

    def increment_session(self):
        """Вызвать в конце каждой игры."""
        self.data["session_count"] = int(self.data.get("session_count", 0)) + 1
        self.data["last_session"] = datetime.datetime.now().isoformat(timespec="seconds")
        self.save()

    def to_payload(self):
        """Подмножество, которое улетает в Google Sheets."""
        return {
            "player_uuid": self.uuid,
            "nickname": self.nickname,
            "age": self.data.get("age", 0),
            "gender": self.data.get("gender", ""),
            "game_experience": self.data.get("game_experience", ""),
            "consent": bool(self.data.get("consent", False)),
        }

# --- Игрок ---
PLAYER_SPEED = 5
DASH_SPEED = 14
DASH_DURATION = 12
DASH_COST = 25
PLAYER_SIZE = 28

# =====================================================================
# ЦВЕТОВАЯ ПАЛИТРА (neon-souls)
# =====================================================================
BG_TOP = (10, 12, 22)
BG_BOTTOM = (2, 3, 8)
ARENA_FLOOR_TOP = (18, 24, 40)
ARENA_FLOOR_BOTTOM = (6, 9, 18)
ARENA_BORDER = (110, 150, 220)
ARENA_BORDER_GLOW = (60, 100, 200)
ARENA_GRID = (38, 55, 90)
ARENA_GRID_BRIGHT = (70, 100, 160)

PLAYER_COL = (90, 230, 140)
PLAYER_HIGHLIGHT = (200, 255, 220)
DASH_COL = (110, 210, 255)
HIT_COL = (255, 70, 90)

BOSS_COL = (200, 55, 60)
BOSS_DARK = (90, 18, 24)
BOSS_CORE_COL = (255, 220, 200)
BOSS_TIRED_COL = (110, 110, 150)
BOSS_DASH_COL = (240, 240, 255)
BOSS_RAM_CHARGE_COL = (255, 150, 0)
BOSS_RAM_LOCK_COL = (255, 80, 0)
BOSS_RAM_ATTACK_COL = (255, 110, 0)

# Ближняя атака босса: квадратный хитбокс (2*half)² от центра rect босса.
BOSS_MELEE_HALF = 140

LASER_SIGHT_COL = (255, 60, 60)
LASER_BEAM_COL = (255, 70, 90)
LASER_CORE_COL = (255, 255, 255)
PROJECTILE_COL = (255, 160, 30)
PROJECTILE_CORE_COL = (255, 250, 200)

# Совместимость с прежним кодом
BG = BG_TOP
WALL = (80, 40, 40)
ARENA_FLOOR = ARENA_FLOOR_TOP

# =====================================================================
# НАСТРОЙКИ СЛОЖНОСТИ
# =====================================================================
# Три режима соответствуют трём уровням стрессовой нагрузки в эксперименте.
# Урон одинаковый (damage_mult = 1.0). Разница — в ИНТЕНСИВНОСТИ потока:
#  • combo_length        — сколько атак в одной серии (без передышки)
#  • energy / regen      — длительность TIRED-паузы между сериями
#  • recovery_factor     — длительность отдельных windup/recovery фаз
#  • laser_charge        — время, пока игрок видит лазерный прицел
#  • projectile_speed    — скорость снарядов (косвенно — окно реакции)
# Усреднённая плотность атак (attacks/sec):
#  EASY ≈ 0.55  ·  MEDIUM ≈ 0.85  ·  HARD ≈ 1.4
DIFFICULTY_SETTINGS = {
    # --- EASY: низкая нагрузка, игрок успевает обдумать каждое движение ---
    "EASY": {
        "boss_speed": 2.5, "boss_energy": 220, "energy_regen": 1.2,
        "laser_charge": 42, "combo_length": 4, "damage_mult": 1.0,
        "melee_scale": 1.0, "ram_speed": 18, "recovery_factor": 0.95,
        "adaptive": False,
        "player_stamina_max": 80, "player_stamina_regen": 0.35,
        "player_dash_cooldown": 30,
        "projectile_speed": 7.0
    },
    # --- MEDIUM: умеренный поток, средний arousal ---
    "MEDIUM": {
        "boss_speed": 3.5, "boss_energy": 500, "energy_regen": 3.0,
        "laser_charge": 26, "combo_length": 6, "damage_mult": 1.0,
        "melee_scale": 1.0, "ram_speed": 26, "recovery_factor": 0.75,
        "adaptive": True,
        "player_stamina_max": 100, "player_stamina_regen": 0.35,
        "player_dash_cooldown": 22,
        "projectile_speed": 10.0
    },
    # --- HARD: непрерывный пресс, реактивный режим, high stress ---
    "HARD": {
        "boss_speed": 4.5, "boss_energy": 1500, "energy_regen": 15.0,
        "laser_charge": 18, "combo_length": 10, "damage_mult": 1.0,
        "melee_scale": 0.75, "ram_speed": 28, "recovery_factor": 0.65,
        "adaptive": True,
        "player_stamina_max": 120, "player_stamina_regen": 0.35,
        "player_dash_cooldown": 16,
        "projectile_speed": 13.5
    }
}

# =====================================================================
# ВИЗУАЛЬНЫЕ УТИЛИТЫ
# =====================================================================
_glow_cache = {}


def get_glow(radius, color, strength=0.55):
    """Кэшированный additive-glow с правильным falloff.

    Поскольку BLEND_ADD игнорирует альфу источника, интенсивность запекается
    напрямую в RGB (pre-multiplied): внешние слои тёмные, центр яркий.
    Чтобы убрать видимые кольца, рисуем гладкий градиент на компактной 64x64
    поверхности (быстро) и масштабируем сглаживанием до нужного размера.
    """
    radius = max(2, int(radius))
    # Округляем радиус для увеличения попаданий в кэш
    radius = ((radius + 1) // 2) * 2
    color = (int(color[0]), int(color[1]), int(color[2]))
    key = (radius, color, round(strength, 3))
    cached = _glow_cache.get(key)
    if cached is not None:
        return cached
    size = radius * 2
    # Базовая лоу-рез поверхность 64x64 кэшируется отдельно по (color, strength)
    base_key = ("base", color, round(strength, 3))
    base = _glow_cache.get(base_key)
    if base is None:
        s = 64
        base = pygame.Surface((s, s), pygame.SRCALPHA)
        cx, cy = s / 2, s / 2
        max_r = s / 2
        # Рисуем плотные концентрические круги, по одному радиусному пикселю —
        # на 64x64 это всего 32 круга, но каждое смещение в 1px = плавный переход.
        for r_int in range(int(max_r), 0, -1):
            d = (max_r - r_int + 1) / max_r  # 0 на краю, 1 в центре
            intensity = ((1.0 - (max_r - d * max_r) / max_r) ** 2.0) * strength
            falloff = (r_int / max_r)  # 0 в центре, 1 на краю
            intensity = ((1.0 - falloff) ** 2.0) * strength
            r_val = min(255, int(color[0] * intensity))
            g_val = min(255, int(color[1] * intensity))
            b_val = min(255, int(color[2] * intensity))
            pygame.draw.circle(base, (r_val, g_val, b_val, 255), (s // 2, s // 2), r_int)
        _glow_cache[base_key] = base
    surf = pygame.transform.smoothscale(base, (size, size))
    _glow_cache[key] = surf
    return surf


def draw_glow(surface, pos, radius, color, blend=pygame.BLEND_ADD, strength=0.55):
    g = get_glow(radius, color, strength)
    r = g.get_width() // 2
    surface.blit(g, (int(pos[0]) - r, int(pos[1]) - r), special_flags=blend)


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_color(a, b, t):
    t = max(0.0, min(1.0, t))
    return (int(lerp(a[0], b[0], t)), int(lerp(a[1], b[1], t)), int(lerp(a[2], b[2], t)))


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


# =====================================================================
# КОНТЕКСТНЫЕ КАТЕГОРИИ ДЛЯ ИИ-БОССА
# =====================================================================
# Эти короткие строковые ключи участвуют в ключе памяти PersistentBrain.
# Гранулярность подобрана, чтобы не дробить память слишком сильно
# (иначе каждая ячейка будет иметь 1-2 наблюдения и предсказание
# окажется случайным). Дополнительно: urgency_cat — «запас до границы»
# зоны текущей атаки (CRITICAL / EDGE / SAFE / …).

def hp_category(hp):
    """Категория HP игрока: высокий / средний / низкий."""
    if hp < 30:
        return "HP_LO"
    if hp < 70:
        return "HP_MID"
    return "HP_HI"


def stam_category(stam):
    """Стамина игрока: можно ли дашнуть, и сколько у него запаса."""
    if stam < DASH_COST:
        return "STAM_LO"   # дашить нельзя
    if stam < 50:
        return "STAM_MID"  # один даш и кончится
    return "STAM_HI"


def heal_category(heal_pos, player_rect):
    """Положение аптечки относительно игрока."""
    if heal_pos is None:
        return "HEAL_NONE"
    d = math.hypot(heal_pos[0] - player_rect.centerx,
                   heal_pos[1] - player_rect.centery)
    if d < 220:
        return "HEAL_NEAR"  # игрок может рвануть на хил
    return "HEAL_FAR"


# =====================================================================
# ЧАСТИЦЫ
# =====================================================================
class Particle:
    __slots__ = ('x', 'y', 'vx', 'vy', 'life', 'life_max', 'size', 'color', 'glow', 'drag', 'gravity', 'shrink')

    def __init__(self, x, y, vx, vy, life, size, color, glow=True, drag=0.94, gravity=0.0, shrink=True):
        self.x = x
        self.y = y
        self.vx = vx
        self.vy = vy
        self.life = life
        self.life_max = life
        self.size = size
        self.color = color
        self.glow = glow
        self.drag = drag
        self.gravity = gravity
        self.shrink = shrink

    def update(self):
        self.x += self.vx
        self.y += self.vy
        self.vy += self.gravity
        self.vx *= self.drag
        self.vy *= self.drag
        self.life -= 1


class ParticleSystem:
    def __init__(self):
        self.list = []

    def burst(self, x, y, count, color, speed=4, life=30, size=4, glow=True,
              spread_angle=None, base_angle=0.0, gravity=0.0, drag=0.93):
        for _ in range(count):
            if spread_angle is None:
                a = random.uniform(0, math.pi * 2)
            else:
                a = base_angle + random.uniform(-spread_angle / 2, spread_angle / 2)
            spd = random.uniform(speed * 0.3, speed)
            self.list.append(Particle(
                x, y,
                math.cos(a) * spd, math.sin(a) * spd,
                life=int(life * random.uniform(0.6, 1.3)),
                size=size * random.uniform(0.7, 1.3),
                color=color, glow=glow, drag=drag, gravity=gravity
            ))

    def trail(self, x, y, color, count=1, vx_jitter=1.0, vy_jitter=1.0, life=18, size=4, glow=True):
        for _ in range(count):
            self.list.append(Particle(
                x + random.uniform(-2, 2),
                y + random.uniform(-2, 2),
                random.uniform(-vx_jitter, vx_jitter),
                random.uniform(-vy_jitter, vy_jitter),
                life=life, size=size * random.uniform(0.7, 1.2),
                color=color, glow=glow, drag=0.9
            ))

    def update(self):
        keep = []
        for p in self.list:
            p.update()
            if p.life > 0:
                keep.append(p)
        self.list = keep

    def draw(self, surf):
        for p in self.list:
            t = max(0.0, p.life / p.life_max)
            r = max(1, int(p.size * (t if p.shrink else 1.0)))
            if p.glow:
                draw_glow(surf, (p.x, p.y), int(r * 3), p.color)
            pygame.draw.circle(surf, (p.color[0], p.color[1], p.color[2]),
                               (int(p.x), int(p.y)), r)


# =====================================================================
# ТРЯСКА ЭКРАНА И ВСПЫШКИ
# =====================================================================
class ScreenShake:
    def __init__(self):
        self.intensity = 0.0
        self.timer = 0

    def trigger(self, intensity, duration=10):
        self.intensity = max(self.intensity, intensity)
        self.timer = max(self.timer, duration)

    def update(self):
        if self.timer > 0:
            self.timer -= 1
            self.intensity *= 0.88
            if self.timer <= 0:
                self.intensity = 0.0

    def offset(self):
        if self.intensity <= 0.2:
            return (0, 0)
        return (int(random.uniform(-self.intensity, self.intensity)),
                int(random.uniform(-self.intensity, self.intensity)))


class FlashOverlay:
    def __init__(self):
        self.alpha = 0
        self.color = (255, 255, 255)

    def trigger(self, alpha, color=(255, 255, 255)):
        if alpha > self.alpha:
            self.alpha = alpha
            self.color = color

    def update(self):
        if self.alpha > 0:
            self.alpha = max(0, self.alpha - 14)

    def draw(self, surf):
        if self.alpha <= 0:
            return
        ov = pygame.Surface(surf.get_size(), pygame.SRCALPHA)
        ov.fill((self.color[0], self.color[1], self.color[2], self.alpha))
        surf.blit(ov, (0, 0))


class FloatingText:
    def __init__(self, x, y, text, color, life=45, size=28):
        self.x = x
        self.y = y
        self.vx = random.uniform(-0.6, 0.6)
        self.vy = -2.2
        self.text = text
        self.color = color
        self.life = life
        self.life_max = life
        self.size = size

    def update(self):
        self.x += self.vx
        self.y += self.vy
        self.vy *= 0.93
        self.life -= 1

    @property
    def alive(self):
        return self.life > 0


class FXManager:
    """Единый менеджер визуальных эффектов."""

    def __init__(self):
        self.particles = ParticleSystem()
        self.shake = ScreenShake()
        self.flash = FlashOverlay()
        self.floating = []
        self.time = 0  # счётчик кадров

    def update(self):
        self.time += 1
        self.particles.update()
        self.shake.update()
        self.flash.update()
        for t in self.floating:
            t.update()
        self.floating = [t for t in self.floating if t.alive]

    def reset(self):
        self.particles.list.clear()
        self.floating.clear()
        self.shake.intensity = 0.0
        self.shake.timer = 0
        self.flash.alpha = 0
        self.time = 0

    def add_floating(self, x, y, text, color):
        self.floating.append(FloatingText(x, y, text, color))


FX = FXManager()


# =====================================================================
# ФОН
# =====================================================================
class StarField:
    """Слабый звёздно-пыльный фон с параллаксом."""

    def __init__(self, width, height, count=160):
        self.w = width
        self.h = height
        self.stars = []
        for _ in range(count):
            self.stars.append([
                random.uniform(0, width),
                random.uniform(0, height),
                random.uniform(0.04, 0.5),
                random.uniform(0.4, 1.8)
            ])

    def update(self):
        for s in self.stars:
            s[1] += s[2]
            if s[1] > self.h:
                s[1] = 0
                s[0] = random.uniform(0, self.w)

    def draw(self, surf):
        for s in self.stars:
            r = s[3]
            brightness = clamp(int(80 + 220 * (s[2] / 0.5)), 80, 255)
            pygame.draw.circle(surf, (brightness, brightness, min(255, brightness + 25)),
                               (int(s[0]), int(s[1])), max(1, int(r)))


def make_bg_gradient(width, height, top_color, bottom_color):
    surf = pygame.Surface((width, height))
    for y in range(height):
        t = y / max(1, height - 1)
        c = lerp_color(top_color, bottom_color, t)
        pygame.draw.line(surf, c, (0, y), (width, y))
    return surf


def make_arena_floor(rect):
    """Пол арены: вертикальный градиент + сетка."""
    surf = pygame.Surface((rect.width, rect.height))
    for y in range(rect.height):
        t = y / max(1, rect.height - 1)
        c = lerp_color(ARENA_FLOOR_TOP, ARENA_FLOOR_BOTTOM, t)
        pygame.draw.line(surf, c, (0, y), (rect.width, y))
    # Большие угловые акценты
    accent = (28, 35, 60)
    pygame.draw.polygon(surf, accent, [(0, 0), (140, 0), (0, 140)])
    pygame.draw.polygon(surf, accent, [(rect.width, 0), (rect.width - 140, 0), (rect.width, 140)])
    pygame.draw.polygon(surf, accent, [(0, rect.height), (140, rect.height), (0, rect.height - 140)])
    pygame.draw.polygon(surf, accent, [
        (rect.width, rect.height),
        (rect.width - 140, rect.height),
        (rect.width, rect.height - 140)
    ])
    # Сетка
    for x in range(0, rect.width + 1, 80):
        pygame.draw.line(surf, ARENA_GRID, (x, 0), (x, rect.height))
    for y in range(0, rect.height + 1, 80):
        pygame.draw.line(surf, ARENA_GRID, (0, y), (rect.width, y))
    # Центральная отметка
    cx, cy = rect.width // 2, rect.height // 2
    pygame.draw.circle(surf, (35, 50, 80), (cx, cy), 90, 2)
    pygame.draw.circle(surf, (45, 65, 100), (cx, cy), 50, 2)
    pygame.draw.line(surf, (45, 65, 100), (cx - 12, cy), (cx + 12, cy), 2)
    pygame.draw.line(surf, (45, 65, 100), (cx, cy - 12), (cx, cy + 12), 2)
    return surf


def make_vignette(width, height):
    """Edge-darkening overlay через лоу-рез радиальный градиент + smoothscale."""
    s = 96
    aspect_w = s
    aspect_h = max(1, int(s * height / width))
    small = pygame.Surface((aspect_w, aspect_h), pygame.SRCALPHA)
    cx, cy = aspect_w / 2, aspect_h / 2
    max_r = math.hypot(cx, cy)
    for y in range(aspect_h):
        for x in range(aspect_w):
            d = math.hypot(x - cx, y - cy) / max_r
            t = clamp((d - 0.35) / 0.65, 0.0, 1.0)
            a = int(220 * t ** 1.8)
            small.set_at((x, y), (0, 0, 0, a))
    return pygame.transform.smoothscale(small, (width, height))


def draw_arena(surface, arena_rect, arena_floor_surf, frame):
    """Рисует арену: тень-подложку, пол, рамку с пульсирующим свечением."""
    # Подложка-тень под ареной для глубины
    shadow = pygame.Rect(arena_rect.x - 18, arena_rect.y - 18,
                         arena_rect.width + 36, arena_rect.height + 36)
    s = pygame.Surface((shadow.width, shadow.height), pygame.SRCALPHA)
    pygame.draw.rect(s, (0, 0, 0, 110), s.get_rect(), border_radius=24)
    surface.blit(s, shadow.topleft)

    # Пол
    surface.blit(arena_floor_surf, arena_rect.topleft)

    # Пульс рамки
    pulse = 0.5 + 0.5 * math.sin(frame * 0.04)
    border_col = lerp_color(ARENA_BORDER, ARENA_BORDER_GLOW, pulse)
    # Внешнее свечение рамки — только контуры, чтобы не заливало всё внутри.
    # Используем альфа-блит (не BLEND_ADD).
    for w, alpha, thickness in [(14, 35, 1), (10, 60, 1), (6, 100, 2)]:
        glow_surf = pygame.Surface(
            (arena_rect.width + w * 2 + 4, arena_rect.height + w * 2 + 4),
            pygame.SRCALPHA
        )
        pygame.draw.rect(
            glow_surf,
            (ARENA_BORDER_GLOW[0], ARENA_BORDER_GLOW[1], ARENA_BORDER_GLOW[2], alpha),
            glow_surf.get_rect().inflate(-2, -2),
            thickness, border_radius=8
        )
        surface.blit(glow_surf, (arena_rect.x - w - 2, arena_rect.y - w - 2))
    # Сама рамка
    pygame.draw.rect(surface, border_col, arena_rect, 3, border_radius=2)
    # Угловые "уголки"
    L = 26
    for (cx, cy, dx1, dy1, dx2, dy2) in [
        (arena_rect.left, arena_rect.top, 1, 0, 0, 1),
        (arena_rect.right, arena_rect.top, -1, 0, 0, 1),
        (arena_rect.left, arena_rect.bottom, 1, 0, 0, -1),
        (arena_rect.right, arena_rect.bottom, -1, 0, 0, -1),
    ]:
        pygame.draw.line(surface, border_col, (cx, cy), (cx + dx1 * L, cy + dy1 * L), 5)
        pygame.draw.line(surface, border_col, (cx, cy), (cx + dx2 * L, cy + dy2 * L), 5)


# =====================================================================
# НАУЧНЫЙ МОДУЛЬ (DISTANCE-AWARE ENTROPY) — БЕЗ ИЗМЕНЕНИЙ
# =====================================================================
class ResearchDataCollector:
    def __init__(self):
        self.total_predictions = 0
        self.successful_predictions = 0
        self.panic_dashes = 0
        self.reaction_times = []
        self.attack_start_time = 0

        self.states = ["LEFT", "RIGHT", "STAY", "DASH"]
        self.context_transitions = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

        self.last_move_state = "STAY"
        self.total_transitions = 0
        self.forced_moves_count = 0
        self.current_attack_context = "IDLE"

        # Метрики, связанные с аптечками
        self.heals_picked = 0
        self.heals_expired = 0
        self.heals_denied_close = 0  # игрок был рядом, но не успел подобрать

        # ---- Расширенные метрики ----
        # Per-frame точность предсказаний: каждый кадр в окне атаки сравнивается
        # текущий ход игрока с прогнозом. Это намного честнее, чем per-attack
        # (которая бинарно "совпало хоть раз / не совпало").
        self.frame_predictions_total = 0
        self.frame_predictions_correct = 0

        # Урон, полученный игроком от боса. Считается как накопленная
        # дельта (сумма падений HP) — это не равно (100 - hp), потому что
        # хилка возвращает HP, а полученный урон при этом не сбрасывается.
        self.damage_taken = 0

        # Дашевая эффективность: сколько дашей реально предотвратили урон.
        self.dashes_used = 0
        self.dashes_evaded_attack = 0  # даш во время активной угрозы
        self.dashes_wasted = 0         # даш без угрозы и не для движения

        # Пока босс в TIRED (реген энергии), научные счётчики не копятся.
        self.metrics_paused = False

    def set_context(self, context_name):
        if self.metrics_paused:
            return
        self.current_attack_context = context_name

    def record_prediction(self, predicted, actual):
        if self.metrics_paused:
            return
        self.total_predictions += 1
        if predicted == actual:
            self.successful_predictions += 1

    def record_frame_prediction(self, predicted, actual):
        """Покадровая accuracy. Каждый вызов = один кадр в окне атаки."""
        if self.metrics_paused:
            return
        self.frame_predictions_total += 1
        if predicted == actual:
            self.frame_predictions_correct += 1

    def record_damage_taken(self, amount):
        if self.metrics_paused:
            return
        if amount > 0:
            self.damage_taken += amount

    def record_dash(self, was_under_threat):
        if self.metrics_paused:
            return
        self.dashes_used += 1
        if was_under_threat:
            self.dashes_evaded_attack += 1
        else:
            self.dashes_wasted += 1

    def record_move(self, move_type, is_forced=False):
        if self.metrics_paused:
            return
        if is_forced:
            self.forced_moves_count += 1
            self.last_move_state = move_type
            return

        ctx = self.current_attack_context if self.current_attack_context else "GENERAL"
        self.context_transitions[ctx][self.last_move_state][move_type] += 1
        self.total_transitions += 1
        self.last_move_state = move_type

    def start_attack_timer(self):
        if self.metrics_paused:
            return
        self.attack_start_time = time.time()

    def record_reaction(self):
        if self.metrics_paused:
            return
        if self.attack_start_time > 0:
            delta = (time.time() - self.attack_start_time) * 1000
            self.reaction_times.append(delta)
            self.attack_start_time = 0

    def get_statistics(self):
        accuracy = (self.successful_predictions / self.total_predictions * 100) if self.total_predictions > 0 else 0
        avg_reaction = sum(self.reaction_times) / len(self.reaction_times) if self.reaction_times else 0

        total_weighted_entropy = 0
        total_events_global = 0

        for context, transitions_map in self.context_transitions.items():
            if context == "IDLE" or context == "GENERAL":
                continue

            context_total = 0
            context_entropy = 0

            for state_from in self.states:
                count_from = sum(transitions_map[state_from].values())
                if count_from == 0:
                    continue
                context_total += count_from

                state_h = 0
                for state_to in self.states:
                    c = transitions_map[state_from][state_to]
                    if c > 0:
                        p = c / count_from
                        state_h -= p * math.log2(p)
                context_entropy += (count_from) * state_h

            if context_total > 0:
                avg_context_h = context_entropy / context_total
                total_weighted_entropy += avg_context_h * context_total
                total_events_global += context_total

        final_entropy = 0
        if total_events_global > 0:
            final_entropy = total_weighted_entropy / total_events_global

        normalized_entropy = final_entropy / 2.0

        # Per-frame accuracy
        frame_acc = 0
        if self.frame_predictions_total > 0:
            frame_acc = (self.frame_predictions_correct
                         / self.frame_predictions_total * 100)

        # Эффективность дашей
        dash_eff = 0
        if self.dashes_used > 0:
            dash_eff = self.dashes_evaded_attack / self.dashes_used * 100

        return {
            # Per-attack accuracy: попало предсказание за окно атаки.
            "Accuracy_Percent": round(accuracy, 2),
            # Per-frame accuracy: на каждом кадре в окне атаки.
            "Accuracy_Frame_Pct": round(frame_acc, 2),
            "Clean_Entropy": round(normalized_entropy, 3),
            "Avg_Reaction_MS": round(avg_reaction, 1),
            "Panic_Dashes": self.panic_dashes,
            "Forced_Moves": self.forced_moves_count,
            # Аптечки
            "Heals_Picked": self.heals_picked,
            "Heals_Denied": self.heals_expired,
            "Heals_Denied_Close": self.heals_denied_close,
            # Эффективность дашей
            "Dashes_Used": self.dashes_used,
            "Dash_Efficiency_Pct": round(dash_eff, 2),
            "Dashes_Wasted": self.dashes_wasted,
            # Урон
            "Damage_Taken": int(self.damage_taken),
        }


# =====================================================================
# СТАТИСТИКА И СОХРАНЕНИЕ
# =====================================================================
def _try_send_to_google_sheets(payload, timeout=GOOGLE_TIMEOUT_SEC):
    """Пытается отправить статистику в Google Sheets через Apps Script.

    Возвращает True при подтверждённом успехе, False при любой проблеме
    (нет интернета, тайм-аут, серверная ошибка, неожиданный ответ).
    """
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            GOOGLE_WEBAPP_URL, data=data,
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
                # Apps Script отвечает {"result":"success"} или {"error":...}
                return parsed.get("result") == "success"
            except Exception:
                # Тело не JSON; считаем успехом если HTTP 2xx.
                return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def _save_local_csv(payload, csv_file="statistics/RESEARCH_DATA_v50.csv"):
    """Записывает строку в локальный CSV (fallback)."""
    if not os.path.exists("statistics"):
        os.makedirs("statistics")
    header = (
        "Timestamp,Player_UUID,Nickname,Session_Num,"
        "Difficulty,Duration_Sec,"
        "AI_Acc_Attack,AI_Acc_Frame,Combat_Rate,Clean_Entropy,"
        "Panic_Dashes,Forced_Moves,"
        "Dashes_Used,Dash_Efficiency,Dashes_Wasted,"
        "Heals_Picked,Heals_Total,Damage_Taken\n"
    )
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    p = payload.get("player", {}) or {}
    nickname = p.get("nickname", "").replace(",", " ")  # CSV-safe
    data_line = (
        f"{timestamp},{p.get('player_uuid', '')},{nickname},"
        f"{payload.get('session_number', 0)},"
        f"{payload['difficulty']},{payload['duration']:.2f},"
        f"{payload['ai_acc_attack']},{payload['ai_acc_frame']},"
        f"{payload['combat_rate']:.2f},{payload['entropy']},"
        f"{payload['panic']},{payload['forced']},"
        f"{payload['dashes_used']},{payload['dash_efficiency']},"
        f"{payload['dashes_wasted']},"
        f"{payload['heals_picked']},{payload['heals_total']},"
        f"{payload['damage_taken']}\n"
    )
    file_exists = os.path.isfile(csv_file)
    with open(csv_file, "a", encoding="utf-8") as f:
        if not file_exists:
            f.write(header)
        f.write(data_line)


def _draw_saving_overlay(screen, fonts, message="Saving stats...",
                         spinner_t=0):
    """Полупрозрачный оверлей со спиннером, пока идёт отправка."""
    sw, sh = screen.get_size()
    overlay = pygame.Surface((sw, sh), pygame.SRCALPHA)
    overlay.fill((4, 6, 14, 200))
    screen.blit(overlay, (0, 0))

    text = fonts["ui"].render(message, True, (220, 230, 250))
    screen.blit(text, (sw // 2 - text.get_width() // 2, sh // 2 - 36))

    # Вращающийся спиннер из 8 точек
    for i in range(8):
        a = spinner_t * 0.18 + i * (math.pi * 2 / 8)
        r = 22
        x = sw // 2 + math.cos(a) * r
        y = sh // 2 + 16 + math.sin(a) * r
        # «голова» ярче, «хвост» темнее
        alpha = int(80 + 175 * (i / 7))
        size = 3 + int(2 * (i / 7))
        col = (140 + alpha // 4, 180 + alpha // 5, 240)
        pygame.draw.circle(screen, col, (int(x), int(y)), size)


def _send_with_spinner(screen, fonts, payload):
    """Запускает отправку в фоне и крутит спиннер до завершения/таймаута.

    Возвращает True при подтверждённом успехе.
    """
    result = {"sent": False, "done": False}

    def _worker():
        try:
            result["sent"] = _try_send_to_google_sheets(payload)
        finally:
            result["done"] = True

    t = threading.Thread(target=_worker, daemon=True)
    t.start()

    clock = pygame.time.Clock()
    spinner_t = 0
    start_t = pygame.time.get_ticks()
    max_wait_ms = (GOOGLE_TIMEOUT_SEC + 2) * 1000

    while not result["done"]:
        # Не блокируем закрытие окна
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return result["sent"]

        spinner_t += 1
        _draw_saving_overlay(screen, fonts, "Saving stats…",
                             spinner_t=spinner_t)
        pygame.display.flip()
        clock.tick(30)

        if pygame.time.get_ticks() - start_t > max_wait_ms:
            break

    return result["sent"]


def save_game_data(player, boss, start_ticks, diff_name, collector,
                   screen=None, fonts=None, profile=None):
    duration = (pygame.time.get_ticks() - start_ticks) / 1000
    stats = collector.get_statistics()

    combat_rate = (boss.combos_won / boss.combos_initiated * 100) \
        if boss.combos_initiated > 0 else 0
    total_heals = stats.get('Heals_Picked', 0) + stats.get('Heals_Denied', 0)

    # ---- Сохраняем brain локально (всегда) ----
    serializable_memory = {}
    for context_key, reactions in boss.brain.memory.items():
        # dict() копия — чтобы json.dumps работал с произвольным mapping.
        serializable_memory[context_key] = dict(reactions)
    brain_json_text = "{}"
    try:
        brain_json_text = json.dumps(serializable_memory)
        with open(BRAIN_FILE, "w", encoding="utf-8") as f:
            f.write(brain_json_text)
    except Exception:
        pass

    # ---- Профиль игрока: до отправки увеличиваем счётчик ----
    if profile is not None:
        profile.increment_session()

    # ---- Формируем payload для Google Sheets ----
    payload = {
        "difficulty": diff_name,
        "duration": round(duration, 2),
        "ai_acc_attack": stats.get('Accuracy_Percent', 0),
        "ai_acc_frame": stats.get('Accuracy_Frame_Pct', 0),
        "combat_rate": round(combat_rate, 2),
        "entropy": stats.get('Clean_Entropy', 0),
        "panic": stats.get('Panic_Dashes', 0),
        "forced": stats.get('Forced_Moves', 0),
        "dashes_used": stats.get('Dashes_Used', 0),
        "dash_efficiency": stats.get('Dash_Efficiency_Pct', 0),
        "dashes_wasted": stats.get('Dashes_Wasted', 0),
        "heals_picked": stats.get('Heals_Picked', 0),
        "heals_total": total_heals,
        "damage_taken": stats.get('Damage_Taken', 0),
        "brain_json": brain_json_text,
        # Информация о игроке (для листа Players в Google Sheets)
        "player": profile.to_payload() if profile is not None else {},
        "session_number": (profile.data.get("session_count", 0)
                           if profile is not None else 0),
    }

    # ---- Сначала пробуем онлайн (со спиннером, если доступен экран) ----
    if screen is not None and fonts is not None:
        sent_ok = _send_with_spinner(screen, fonts, payload)
    else:
        sent_ok = _try_send_to_google_sheets(payload)

    # Если онлайн не получилось — пишем локально, чтобы данные не пропали.
    if not sent_ok:
        try:
            _save_local_csv(payload)
        except Exception:
            pass
    # Лог в консоль для отладки
    print("[save_game_data] online=" + ("OK" if sent_ok else "FAIL -> CSV"))


def load_brain():
    if not os.path.exists(BRAIN_FILE):
        return {}
    try:
        with open(BRAIN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# =====================================================================
# BRAIN (марковская память + urgency_cat в ключе контекста)
# =====================================================================
class PersistentBrain:
    def __init__(self):
        self.memory = defaultdict(lambda: defaultdict(int))
        loaded_data = load_brain()
        for k, v in loaded_data.items():
            self.memory[k] = defaultdict(int, v)
        self.current_context = None
        self.active_prediction = None
        self.last_stat_move = None

    # ---- категоризация расстояния и шага комбо (статические) ----
    @staticmethod
    def _dist_cat(dist):
        if dist < 200:
            return "NEAR"
        if dist < 500:
            return "MID"
        return "FAR"

    @staticmethod
    def _step_cat(combo_step):
        if combo_step == 0:
            return "START"
        if combo_step < 3:
            return "MID"
        return "END"

    @staticmethod
    def _build_key(attack_type, step_cat, dist_cat, player_zone,
                   hp_cat, stam_cat, heal_cat, urgency_cat, history_str):
        # Все поля контекста собираются здесь — единая точка истины.
        return (f"{attack_type}|{step_cat}|{dist_cat}|{player_zone}"
                f"|{hp_cat}|{stam_cat}|{heal_cat}|{urgency_cat}|{history_str}")

    def record_attack_start(self, attack_type, dist, move_history, combo_step,
                            player_zone, hp_cat="HP_HI", stam_cat="STAM_HI",
                            heal_cat="HEAL_NONE", urgency_cat="EDGE"):
        history_str = "->".join(move_history)
        self.current_context = self._build_key(
            attack_type, self._step_cat(combo_step), self._dist_cat(dist),
            player_zone, hp_cat, stam_cat, heal_cat, urgency_cat, history_str
        )

    def record_player_reaction(self, player_move, is_dashing,
                               dash_started_this_frame, collector,
                               is_forced, player_took_damage, is_threat_active):
        if collector.metrics_paused:
            return
        move_code = "STAY"
        if is_dashing or dash_started_this_frame:
            move_code = "DASH"
        elif player_move < 0:
            move_code = "LEFT"
        elif player_move > 0:
            move_code = "RIGHT"

        if is_threat_active:
            if move_code != self.last_stat_move:
                collector.record_move(move_code, is_forced)
                self.last_stat_move = move_code

        # Метрика эффективности дэшей: учитывается каждый даш
        # вне зависимости от того, активен ли контекст атаки.
        if dash_started_this_frame:
            collector.record_dash(was_under_threat=is_forced)

        if dash_started_this_frame and not self.current_context:
            collector.panic_dashes += 1
            return

        if not self.current_context:
            return

        # === Per-frame accuracy ===
        # Каждый кадр в окне атаки сравниваем фактический ход
        # с прогнозом. Это даёт честную «покадровую» метрику.
        if self.active_prediction is not None:
            collector.record_frame_prediction(self.active_prediction, move_code)

        # === Обновление памяти (с decay-on-write) ===
        # Новые наблюдения добавляются с весом 1.0, при этом
        # все остальные записи в этом контексте умножаются на DECAY.
        # Это означает, что свежие паттерны медленно вытесняют старые.
        if not player_took_damage:
            try:
                parts = self.current_context.split("|")
                # Префикс контекста = всё кроме истории (последнее поле).
                base_prefix = "|".join(parts[:-1])
                history_str = parts[-1]
                moves = history_str.split("->")
                for i in range(len(moves)):
                    sub_hist = "->".join(moves[i:])
                    key = f"{base_prefix}|{sub_hist}"
                    self._add_observation(key, move_code)
            except Exception:
                self._add_observation(self.current_context, move_code)

        # === Per-attack accuracy ===
        # Если предсказание совпало хотя бы раз за окно — успех (как было).
        if self.active_prediction:
            if self.active_prediction == move_code:
                collector.record_prediction(self.active_prediction, move_code)
                self.active_prediction = None

        if dash_started_this_frame:
            collector.record_reaction()
            self.current_context = None

    DECAY_PER_OBS = 0.985  # фактор затухания при каждом новом наблюдении

    def _add_observation(self, key, move_code):
        """Записать наблюдение с decay существующих счётчиков."""
        entry = self.memory.get(key)
        if entry is None:
            # Создаём вручную, чтобы быть совместимыми с обычным dict.
            entry = defaultdict(int)
            self.memory[key] = entry
        # Применяем decay к уже накопленным движениям
        for k in list(entry.keys()):
            entry[k] *= self.DECAY_PER_OBS
            # Совсем мелкие хвосты выбрасываем, чтобы не раздувать память
            if entry[k] < 0.05:
                del entry[k]
        # Свежее наблюдение
        entry[move_code] = entry.get(move_code, 0.0) + 1.0

    def finalize_prediction(self, collector):
        if self.active_prediction:
            if not collector.metrics_paused:
                collector.record_prediction(self.active_prediction, "MISS")
            self.active_prediction = None
        self.current_context = None

    def predict_reaction(self, attack_type, dist, move_history, combo_step,
                         player_zone, hp_cat="HP_HI", stam_cat="STAM_HI",
                         heal_cat="HEAL_NONE", urgency_cat="EDGE"):
        #  1) точное совпадение полей контекста
        #  2) backoff: heal → stam → hp, и параллельно ослабление urgency_cat
        step_cat = self._step_cat(combo_step)
        dist_cat = self._dist_cat(dist)

        ctx_variants = [
            (hp_cat, stam_cat, heal_cat),
            (hp_cat, stam_cat, "HEAL_NONE"),  # игнор аптечки
            (hp_cat, "STAM_HI", "HEAL_NONE"),  # игнор стамины
            ("HP_HI", "STAM_HI", "HEAL_NONE"),  # совсем общий
        ]
        urgency_variants = [
            urgency_cat, "EDGE", "CRITICAL", "SAFE", "NORMAL",
        ]

        self.active_prediction = None
        MIN_OBSERVATIONS = 3.0
        MIN_DOMINANCE = 0.40

        fallback_pred = None
        for hp_v, stam_v, heal_v in ctx_variants:
            for ur_v in urgency_variants:
                for i in range(len(move_history)):
                    sub_moves = move_history[i:]
                    history_str = "->".join(sub_moves)
                    key = self._build_key(
                        attack_type, step_cat, dist_cat, player_zone,
                        hp_v, stam_v, heal_v, ur_v, history_str
                    )
                    reactions = self.memory.get(key)
                    if not reactions:
                        continue
                    total = sum(reactions.values())
                    top_move, top_count = max(reactions.items(),
                                              key=lambda kv: kv[1])
                    dominance = top_count / total if total > 0 else 0
                    if total >= MIN_OBSERVATIONS and dominance >= MIN_DOMINANCE:
                        self.active_prediction = top_move
                        return top_move
                    if fallback_pred is None:
                        fallback_pred = top_move

        # Без надёжного сигнала — active_prediction остаётся None,
        # accuracy не пострадает; для прицеливания вернём fallback.
        return fallback_pred


# =====================================================================
# PREDICTOR — БЕЗ ИЗМЕНЕНИЙ
# =====================================================================
class Predictor:
    def __init__(self, brain):
        self.brain = brain
        self.attack_stats = {
            "SHOOT": {"hits": 0, "uses": 0},
            "SHOTGUN": {"hits": 0, "uses": 0},
            "MELEE": {"hits": 0, "uses": 0},
            "RAM": {"hits": 0, "uses": 0}
        }

    def record_attack_use(self, attack_type):
        if attack_type in self.attack_stats:
            self.attack_stats[attack_type]["uses"] += 1

    def record_attack_hit(self, attack_type):
        if attack_type in self.attack_stats:
            self.attack_stats[attack_type]["hits"] += 1

    def get_tactical_attack(self, player_rect, boss_rect, player_stamina,
                            heal_pos=None, player_hp=100):
        dx = player_rect.centerx - boss_rect.centerx
        dy = player_rect.centery - boss_rect.centery
        dist = math.hypot(dx, dy)
        if player_stamina < DASH_COST:
            return random.choice(["SHOTGUN", "RAM", "MELEE"])

        # === Логика отрицания аптечки ===
        # Если на поле лежит хил, и игрок не на полном HP, мы хотим:
        #  • если игрок и аптечка оба ближе к нам, чем друг к другу — давим в ближнем бою;
        #  • если аптечка ближе к игроку — закидываем зону площадными атаками
        #    (SHOTGUN — конус по линии "игрок→аптечка", RAM — таран в направлении хила).
        if heal_pos is not None and player_hp < 95:
            heal_dist_player = math.hypot(player_rect.centerx - heal_pos[0],
                                          player_rect.centery - heal_pos[1])
            heal_dist_boss = math.hypot(boss_rect.centerx - heal_pos[0],
                                        boss_rect.centery - heal_pos[1])
            # Игрок ближе к аптечке — нужно перекрывать подход.
            if heal_dist_player < heal_dist_boss:
                # Чем ниже HP — тем активнее будем мешать (игрок скорее побежит).
                if player_hp < 40:
                    return random.choice(["SHOTGUN", "SHOTGUN", "RAM", "SHOOT"])
                else:
                    return random.choice(["SHOTGUN", "RAM", "SHOOT", "SHOTGUN"])
            else:
                # Бос рядом с аптечкой — лучше держать давление в ближнем бою,
                # чтобы игрок не успел пройти.
                if dist < 220:
                    return random.choice(["MELEE", "SHOTGUN", "MELEE"])

        if dist < 200:
            valid_attacks = ["MELEE", "SHOTGUN", "MELEE"]
        elif dist > 500:
            valid_attacks = ["SHOOT", "RAM", "SHOOT"]
        else:
            valid_attacks = ["RAM", "SHOOT", "SHOTGUN"]
        valid_attacks.append(self.get_best_stat_attack())
        return random.choice(valid_attacks)

    def get_best_stat_attack(self):
        try:
            return max(self.attack_stats,
                       key=lambda k: self.attack_stats[k]["hits"] / (self.attack_stats[k]["uses"] + 1))
        except Exception:
            return "SHOOT"

    def get_player_zone(self, player_rect, arena_rect):
        dx = abs(player_rect.centerx - arena_rect.centerx)
        dy = abs(player_rect.centery - arena_rect.centery)
        if dx < 250 and dy < 250:
            return "CENTER"
        return "WALL"

    def get_spatial_context(self, player_rect, arena_rect):
        if player_rect.centerx < arena_rect.left + 120:
            return "WALL_L"
        if player_rect.centerx > arena_rect.right - 120:
            return "WALL_R"
        if player_rect.centery < arena_rect.top + 120:
            return "WALL_U"
        if player_rect.centery > arena_rect.bottom - 120:
            return "WALL_D"
        return "OPEN"

    def get_aim_offset(self, attack_type, dist, move_history_deque, player_zone,
                       projectile_speed=12, combo_step=0,
                       hp_cat="HP_HI", stam_cat="STAM_HI", heal_cat="HEAL_NONE",
                       urgency_cat="EDGE"):
        hist_list = list(move_history_deque)
        if hist_list and hist_list[-1] == "DASH":
            return 0

        predicted_intent = self.brain.predict_reaction(
            attack_type, dist, hist_list, combo_step, player_zone,
            hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
            urgency_cat=urgency_cat
        )

        time_to_impact = dist / projectile_speed
        predicted_velocity_x = 0
        if predicted_intent == "LEFT":
            predicted_velocity_x = -PLAYER_SPEED
        elif predicted_intent == "RIGHT":
            predicted_velocity_x = PLAYER_SPEED
        elif predicted_intent == "DASH":
            last_move = hist_list[-1]
            if last_move == "LEFT":
                predicted_velocity_x = -DASH_SPEED * 1.5
            elif last_move == "RIGHT":
                predicted_velocity_x = DASH_SPEED * 1.5
            else:
                predicted_velocity_x = 0

        aim_offset = predicted_velocity_x * time_to_impact
        aim_offset = max(-300, min(300, aim_offset))
        return aim_offset


# =====================================================================
# ИГРОК
# =====================================================================
class Player:
    def __init__(self, arena_rect, difficulty_config):
        self.arena = arena_rect
        self.rect = pygame.Rect(arena_rect.centerx, arena_rect.bottom - 150, PLAYER_SIZE, PLAYER_SIZE)
        self.color = PLAYER_COL
        self.stamina_max = difficulty_config["player_stamina_max"]
        self.stamina_regen = difficulty_config["player_stamina_regen"]
        self.stamina = self.stamina_max
        self.dash_cooldown_max = difficulty_config["player_dash_cooldown"]
        self.is_dashing = False
        self.dash_timer = 0
        self.dash_cd = 0
        self.dash_vec = (0, 0)
        self.hp = 100
        self.dead = False
        self.move_state_history = deque(["STAY"] * 5, maxlen=5)
        self.last_recorded_move = "STAY"
        self.frames_since_record = 0
        self.move_history = deque(maxlen=20)
        self.dash_started_this_frame = False
        self.took_damage_this_frame = False
        # визуал
        self.facing = pygame.Vector2(0, -1)
        self.hit_flash = 0
        self.hp_display = 100.0  # сглаженное значение для HUD
        # неуязвимость (даётся, например, после прохождения 3-минутного рубежа)
        self.invuln_timer = 0
        self.invuln_max = 1

    def update(self, keys):
        if self.dead:
            return 0
        self.dash_started_this_frame = False
        self.took_damage_this_frame = False
        if self.dash_cd > 0:
            self.dash_cd -= 1
        if self.invuln_timer > 0:
            self.invuln_timer -= 1
        if self.stamina < self.stamina_max:
            self.stamina += self.stamina_regen

        move_dir = 0
        dx, dy = 0, 0
        if keys[pygame.K_a]:
            dx -= 1
            move_dir = -1
        if keys[pygame.K_d]:
            dx += 1
            move_dir = 1
        if keys[pygame.K_w]:
            dy -= 1
        if keys[pygame.K_s]:
            dy += 1
        if dx != 0 and dy != 0:
            dx *= 0.707
            dy *= 0.707

        # Запомнить направление взгляда
        if dx != 0 or dy != 0:
            self.facing = pygame.Vector2(dx, dy)
            if self.facing.length_squared() > 0:
                self.facing = self.facing.normalize()

        current_state = "STAY"
        if move_dir < 0:
            current_state = "LEFT"
        elif move_dir > 0:
            current_state = "RIGHT"

        self.frames_since_record += 1
        if current_state != self.last_recorded_move or self.frames_since_record > 10:
            self.move_state_history.append(current_state)
            self.last_recorded_move = current_state
            self.frames_since_record = 0

        if keys[pygame.K_SPACE] and self.stamina >= DASH_COST and self.dash_cd == 0:
            if dx != 0 or dy != 0:
                self.is_dashing = True
                self.dash_started_this_frame = True
                self.dash_timer = DASH_DURATION
                self.dash_cd = self.dash_cooldown_max
                self.stamina -= DASH_COST
                self.dash_vec = (dx, dy)
                self.move_state_history.append("DASH")
                # FX: вспышка-burst в направлении дэша
                FX.particles.burst(
                    self.rect.centerx, self.rect.centery,
                    count=18, color=DASH_COL, speed=6, life=22, size=4,
                    spread_angle=math.pi * 0.7,
                    base_angle=math.atan2(dy, dx) + math.pi
                )
                FX.shake.trigger(3, 6)
                return move_dir

        if self.is_dashing:
            self.rect.x += self.dash_vec[0] * DASH_SPEED
            self.rect.y += self.dash_vec[1] * DASH_SPEED
            self.dash_timer -= 1
            self.color = DASH_COL
            # FX-хвост
            FX.particles.trail(
                self.rect.centerx - self.dash_vec[0] * 8,
                self.rect.centery - self.dash_vec[1] * 8,
                DASH_COL, count=2, vx_jitter=1.4, vy_jitter=1.4, life=18, size=5
            )
            if self.dash_timer <= 0:
                self.is_dashing = False
                self.color = PLAYER_COL
            self.clamp_to_arena()
            return move_dir

        self.rect.x += dx * PLAYER_SPEED
        self.rect.y += dy * PLAYER_SPEED
        self.clamp_to_arena()
        return move_dir

    def clamp_to_arena(self):
        self.rect.clamp_ip(self.arena)

    def take_damage(self, amount):
        if self.dead or self.is_dashing:
            return False
        if self.invuln_timer > 0:
            # Щит поглощает попадание — небольшие искры дефлекта
            FX.particles.burst(
                self.rect.centerx, self.rect.centery,
                count=8, color=(170, 230, 255), speed=4, life=16, size=3
            )
            return False
        self.hp -= amount
        self.took_damage_this_frame = True
        self.color = HIT_COL
        self.hit_flash = 12
        # FX
        FX.particles.burst(
            self.rect.centerx, self.rect.centery,
            count=22, color=HIT_COL, speed=5, life=28, size=4
        )
        FX.shake.trigger(7 + min(8, amount // 5), 14)
        FX.flash.trigger(80, (180, 30, 40))
        FX.add_floating(self.rect.centerx, self.rect.top - 6, f"-{int(amount)}", (255, 110, 110))
        if self.hp <= 0:
            self.hp = 0
            self.dead = True
            FX.shake.trigger(18, 40)
            FX.flash.trigger(160, (220, 40, 40))
            FX.particles.burst(
                self.rect.centerx, self.rect.centery,
                count=80, color=HIT_COL, speed=8, life=60, size=6
            )
        return True

    def grant_invuln(self, frames=60):
        """Даёт неуязвимость на N кадров (по умолчанию ~1 секунда при 60 FPS)."""
        self.invuln_timer = frames
        self.invuln_max = max(1, frames)
        # Эффект активации щита — ярко-голубая вспышка и кольцо частиц
        FX.particles.burst(
            self.rect.centerx, self.rect.centery,
            count=28, color=(140, 220, 255), speed=6, life=28, size=5
        )
        FX.flash.trigger(70, (140, 200, 255))
        FX.shake.trigger(2, 4)

    # ----------------- РИСОВАНИЕ -----------------
    def draw(self, surface, frame=0):
        if self.dead:
            return

        cx, cy = self.rect.center
        # Решаем цвет
        if self.is_dashing:
            base_col = DASH_COL
        elif self.hit_flash > 0:
            base_col = HIT_COL
        else:
            base_col = PLAYER_COL

        # Аура (additive)
        aura_radius = 38 + int(8 * (0.5 + 0.5 * math.sin(frame * 0.12)))
        if self.is_dashing:
            aura_radius = 60
        draw_glow(surface, (cx, cy), aura_radius, base_col)

        # Тень под игроком
        shadow = pygame.Surface((self.rect.width + 14, 10), pygame.SRCALPHA)
        pygame.draw.ellipse(shadow, (0, 0, 0, 110), shadow.get_rect())
        surface.blit(shadow, (cx - shadow.get_width() // 2, self.rect.bottom - 4))

        # Мерцание при попадании
        if self.hit_flash > 0:
            self.hit_flash -= 1
            if (self.hit_flash // 2) % 2 == 0:
                base_col = HIT_COL

        # Тело: внешняя рамка + основной квадрат + хайлайт сверху
        body_rect = self.rect.inflate(2, 2)
        outline_col = lerp_color(base_col, (0, 0, 0), 0.55)
        pygame.draw.rect(surface, outline_col, body_rect, border_radius=7)
        inner = self.rect.inflate(-4, -4)
        pygame.draw.rect(surface, base_col, inner, border_radius=6)
        # Верхний хайлайт
        hl = inner.copy()
        hl.height = max(4, hl.height // 2)
        hl_surf = pygame.Surface((hl.width, hl.height), pygame.SRCALPHA)
        pygame.draw.rect(hl_surf, (255, 255, 255, 70), hl_surf.get_rect(), border_radius=6)
        surface.blit(hl_surf, hl.topleft)

        # Сглаживание HP-бара
        self.hp_display += (self.hp - self.hp_display) * 0.18

        # Маленький HP-бар над игроком (как был)
        bar_w = self.rect.width
        bar_x = self.rect.x
        bar_y = self.rect.y - 14
        pygame.draw.rect(surface, (40, 8, 14), (bar_x, bar_y, bar_w, 5), border_radius=2)
        hp_w = max(0, int(bar_w * (self.hp_display / 100)))
        if hp_w > 0:
            pygame.draw.rect(surface, (90, 220, 110), (bar_x, bar_y, hp_w, 5), border_radius=2)

        # Стрелочка-направление при движении (тонкий акцент)
        if self.facing.length_squared() > 0:
            tip = (cx + self.facing.x * 22, cy + self.facing.y * 22)
            left = (cx + self.facing.x * 12 + (-self.facing.y) * 5,
                    cy + self.facing.y * 12 + self.facing.x * 5)
            right = (cx + self.facing.x * 12 - (-self.facing.y) * 5,
                     cy + self.facing.y * 12 - self.facing.x * 5)
            pygame.draw.polygon(surface, (255, 255, 255, 180), [tip, left, right])

        # Щит (если активна неуязвимость)
        if self.invuln_timer > 0:
            self._draw_shield(surface, frame)

    def _draw_shield(self, surface, frame):
        """Гексагональный щит вокруг игрока во время неуязвимости."""
        cx, cy = self.rect.center
        t = self.invuln_timer / max(1, self.invuln_max)  # 1 → 0
        radius = 32 + int(4 * math.sin(frame * 0.3))
        shield_col = (130, 210, 255)

        # Внешнее свечение пульсирует
        glow_strength = 0.45 * (0.6 + 0.4 * t)
        draw_glow(surface, (cx, cy), int(radius * 1.6), shield_col, strength=glow_strength)

        # Гексагональный контур (вращается, мерцает в конце)
        rot = frame * 0.05
        n = 6
        flicker = 1.0
        if t < 0.3:  # последние 30% времени мерцает
            flicker = 0.5 + 0.5 * math.sin(frame * 0.8)
        line_alpha = int((180 + 60 * math.sin(frame * 0.3)) * flicker)
        line_alpha = clamp(line_alpha, 0, 255)

        size = int(radius * 2.5)
        s = pygame.Surface((size, size), pygame.SRCALPHA)
        sc_x = size // 2
        sc_y = size // 2
        sp = []
        for i in range(n):
            a = rot + i * (math.pi * 2 / n)
            sp.append((sc_x + math.cos(a) * radius, sc_y + math.sin(a) * radius))

        # Заливка слабая, контур ярче
        pygame.draw.polygon(s, (130, 200, 255, max(0, int(40 * t))), sp)
        pygame.draw.polygon(s, (180, 230, 255, line_alpha), sp, 3)
        pygame.draw.polygon(s, (220, 240, 255, line_alpha // 2), sp, 1)

        # Внутренние диагональные линии (на каждые 2 вершины)
        for i in range(n):
            a1 = rot + i * (math.pi * 2 / n)
            a2 = rot + (i + 2) * (math.pi * 2 / n)
            x1 = sc_x + math.cos(a1) * radius
            y1 = sc_y + math.sin(a1) * radius
            x2 = sc_x + math.cos(a2) * radius
            y2 = sc_y + math.sin(a2) * radius
            pygame.draw.line(s, (140, 210, 255, line_alpha // 4), (x1, y1), (x2, y2), 1)

        surface.blit(s, (cx - sc_x, cy - sc_y))

        # Маленькие искры на вершинах (украшение)
        for i in range(n):
            a = rot + i * (math.pi * 2 / n)
            sx = cx + math.cos(a) * radius
            sy = cy + math.sin(a) * radius
            spark_r = 2 + int(2 * (0.5 + 0.5 * math.sin(frame * 0.4 + i)))
            pygame.draw.circle(surface, (220, 240, 255), (int(sx), int(sy)), spark_r)


# =====================================================================
# АТАКИ
# =====================================================================
class LaserBeam:
    def __init__(self, start_pos, target_pos, charge_time, attack_type, dmg_mult=1.0):
        self.start_pos = start_pos
        self.target_pos = target_pos
        self.charge_total = max(1, charge_time)
        self.charge_timer = charge_time
        self.fire_timer = 0
        self.fire_total = 10
        self.fired = False
        self.done = False
        self.hit_registered = False
        self.dmg_mult = dmg_mult
        self.attack_type = attack_type
        angle = math.atan2(target_pos[1] - start_pos[1], target_pos[0] - start_pos[0])
        self.angle = angle
        self.end_pos = (start_pos[0] + math.cos(angle) * 2200,
                        start_pos[1] + math.sin(angle) * 2200)

    def update(self, player, boss):
        if self.done:
            return
        if self.charge_timer > 0:
            self.charge_timer -= 1
            if self.charge_timer <= 0:
                self.fired = True
                self.fire_timer = self.fire_total
                # FX вспышки выстрела
                FX.flash.trigger(110, (255, 120, 130))
                FX.shake.trigger(9, 16)
                FX.particles.burst(
                    self.start_pos[0], self.start_pos[1],
                    count=18, color=LASER_BEAM_COL, speed=7, life=22, size=4,
                    spread_angle=0.7, base_angle=self.angle
                )
                if self.check_collision(player.rect) and not self.hit_registered:
                    dmg = 25 * self.dmg_mult
                    if player.take_damage(dmg):
                        boss.hits_landed += 1
                        boss.current_combo_hit = True
                        boss.predictor.record_attack_hit("SHOOT")
                        self.hit_registered = True
        elif self.fired:
            self.fire_timer -= 1
            if self.fire_timer <= 0:
                self.done = True

    def check_collision(self, rect):
        return bool(rect.clipline(self.start_pos, self.end_pos))

    def draw(self, surface):
        if self.charge_timer > 0:
            charge_progress = 1.0 - (self.charge_timer / self.charge_total)

            # Прицельная пунктирная линия (нормальная альфа, без BLEND_ADD)
            self._draw_dashed_line(surface, self.start_pos, self.end_pos,
                                   (220, 60, 60), dash=14, gap=10, thickness=2,
                                   offset=int(pygame.time.get_ticks() * 0.15))

            # Тонкий нарастающий "телеграф"-лучик через альфа-блит
            beam_alpha = int(35 + 110 * charge_progress)
            beam_width = max(2, int(2 + 9 * charge_progress))
            beam_surf = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
            pygame.draw.line(beam_surf,
                             (255, 80, 90, beam_alpha),
                             self.start_pos, self.end_pos, beam_width)
            surface.blit(beam_surf, (0, 0))

            # Ретикл в точке наводки
            tx, ty = self.target_pos
            ring_r = int(10 + 16 * (1 - charge_progress))
            pulse = 0.5 + 0.5 * math.sin(pygame.time.get_ticks() * 0.02)
            draw_glow(surface, (tx, ty), int(34 + 22 * charge_progress),
                      lerp_color(LASER_SIGHT_COL, (255, 255, 255), charge_progress * 0.4),
                      strength=0.55 + 0.3 * charge_progress)
            pygame.draw.circle(surface, LASER_SIGHT_COL, (int(tx), int(ty)), ring_r, 2)
            pygame.draw.circle(surface, (255, 255, 255), (int(tx), int(ty)),
                               max(2, int(3 + 4 * pulse)))

            # Накапливающаяся "точка" у самого босса
            spark = int(5 + 12 * charge_progress)
            draw_glow(surface, self.start_pos,
                      int(22 + 28 * charge_progress),
                      lerp_color(LASER_SIGHT_COL, (255, 255, 255), charge_progress),
                      strength=0.65)
            pygame.draw.circle(surface,
                               lerp_color(LASER_BEAM_COL, (255, 255, 255), charge_progress),
                               (int(self.start_pos[0]), int(self.start_pos[1])), spark)

            # Кружащиеся вокруг искры на финале зарядки
            if charge_progress > 0.5:
                for i in range(3):
                    a = pygame.time.get_ticks() * 0.02 + i * (math.pi * 2 / 3)
                    rr = 22 + 8 * math.sin(pygame.time.get_ticks() * 0.04 + i)
                    px = self.start_pos[0] + math.cos(a) * rr
                    py = self.start_pos[1] + math.sin(a) * rr
                    pygame.draw.circle(surface, (255, 220, 180), (int(px), int(py)), 3)

        elif self.fired:
            t = self.fire_timer / self.fire_total
            # Нежный внешний glow вдоль луча через альфа-блит (НЕ BLEND_ADD,
            # иначе вся длина 2200px засветит экран в белый).
            glow_w = int(46 * t + 18)
            glow_alpha = int(70 * t + 35)
            beam_surf = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
            pygame.draw.line(beam_surf,
                             (255, 80, 90, glow_alpha),
                             self.start_pos, self.end_pos, glow_w)
            surface.blit(beam_surf, (0, 0))
            # Основной красный луч (полупрозрачный)
            beam2 = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
            pygame.draw.line(beam2, (255, 90, 100, 200),
                             self.start_pos, self.end_pos, int(28 * t + 6))
            surface.blit(beam2, (0, 0))
            # Белое горячее ядро (опаковое)
            pygame.draw.line(surface, LASER_CORE_COL, self.start_pos, self.end_pos,
                             max(3, int(11 * t + 3)))
            # Стартовая искра
            draw_glow(surface, self.start_pos, 60, (255, 220, 200), strength=0.85)

    @staticmethod
    def _draw_dashed_line(surface, start, end, color, dash=10, gap=6, thickness=1, offset=0):
        x1, y1 = start
        x2, y2 = end
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length == 0:
            return
        ux, uy = dx / length, dy / length
        d = -((offset) % (dash + gap))
        while d < length:
            s = max(0, d)
            e = min(length, d + dash)
            if e > s:
                pygame.draw.line(surface, color,
                                 (x1 + ux * s, y1 + uy * s),
                                 (x1 + ux * e, y1 + uy * e), thickness)
            d += dash + gap


class Projectile:
    def __init__(self, x, y, angle, speed, dmg_mult=1.0):
        self.x = x
        self.y = y
        self.dx = math.cos(angle) * speed
        self.dy = math.sin(angle) * speed
        self.angle = angle
        self.radius = 12
        self.damage = 7.5 * dmg_mult
        self.done = False
        self.lifetime = 120

    def update(self, player, boss, arena_rect):
        if self.done:
            return
        self.x += self.dx
        self.y += self.dy
        self.lifetime -= 1
        # Хвост-частицы
        FX.particles.trail(self.x - self.dx * 0.4, self.y - self.dy * 0.4,
                           PROJECTILE_COL, count=1, vx_jitter=0.6, vy_jitter=0.6,
                           life=14, size=4)
        if not arena_rect.collidepoint(self.x, self.y) or self.lifetime <= 0:
            self.done = True
            FX.particles.burst(self.x, self.y, count=6,
                               color=PROJECTILE_COL, speed=2.5, life=18, size=3)
            return
        p_rect = pygame.Rect(self.x - self.radius, self.y - self.radius,
                             self.radius * 2, self.radius * 2)
        if p_rect.colliderect(player.rect):
            if player.take_damage(self.damage):
                boss.hits_landed += 1
                boss.current_combo_hit = True
                boss.predictor.record_attack_hit("SHOTGUN")
            FX.particles.burst(self.x, self.y, count=14,
                               color=PROJECTILE_COL, speed=5, life=22, size=4)
            self.done = True

    def draw(self, surface):
        # Glow halo
        draw_glow(surface, (self.x, self.y), 26, PROJECTILE_COL)
        # Основной "огненный шар"
        pygame.draw.circle(surface, PROJECTILE_COL,
                           (int(self.x), int(self.y)), self.radius)
        # Внутреннее яркое ядро
        pygame.draw.circle(surface, PROJECTILE_CORE_COL,
                           (int(self.x), int(self.y)), self.radius - 5)


# =====================================================================
# АПТЕЧКА (HealItem)
# =====================================================================
class HealItem:
    """Зелёная аптечка: появляется раз в минуту, живёт 10 секунд, при подборе
    полностью восстанавливает HP. Подбор — простая коллизия с игроком.
    """

    PICKUP_RADIUS = 26  # для коллизии (немного шире спрайта — чтобы было приятно)
    SPRITE_SIZE = 22

    def __init__(self, x, y, lifetime=600):
        self.x = float(x)
        self.y = float(y)
        self.lifetime = lifetime
        self.lifetime_max = lifetime
        self.collected = False
        self.expired = False
        self.spin = 0.0
        self.bob = random.uniform(0, math.pi * 2)
        self.spawn_anim = 0  # отсчёт анимации появления
        self.rect = pygame.Rect(
            int(x) - self.PICKUP_RADIUS, int(y) - self.PICKUP_RADIUS,
            self.PICKUP_RADIUS * 2, self.PICKUP_RADIUS * 2
        )

    @property
    def done(self):
        return self.collected or self.expired

    def update(self, player):
        if self.done:
            return
        self.lifetime -= 1
        self.spin += 0.04
        self.bob += 0.1
        self.spawn_anim = min(self.spawn_anim + 1, 30)
        # Покачивание Y учитываем при коллизии — двигаем rect
        self.rect.center = (int(self.x), int(self.y + math.sin(self.bob) * 4))

        if self.lifetime <= 0:
            self.expired = True
            FX.particles.burst(self.x, self.y, count=14,
                               color=(140, 200, 160), speed=3, life=22, size=3)
            return

        # Подбор игроком
        if not player.dead and self.rect.colliderect(player.rect):
            self.collect(player)

    def collect(self, player):
        if self.collected:
            return
        self.collected = True
        old_hp = player.hp
        player.hp = 100
        gained = max(0, int(round(100 - old_hp)))
        # Сглаженное HP-значение (HUD) тоже подтянем плавно — само догонит
        FX.particles.burst(
            player.rect.centerx, player.rect.centery,
            count=36, color=(140, 240, 160), speed=7, life=36, size=5
        )
        FX.flash.trigger(60, (140, 240, 160))
        FX.add_floating(
            player.rect.centerx, player.rect.top - 10,
            f"+{gained}" if gained > 0 else "FULL",
            (160, 255, 180)
        )

    def draw(self, surface, frame=0):
        if self.done:
            return
        cx = int(self.x)
        cy = int(self.y + math.sin(self.bob) * 4)

        # Анимация появления (scale-in)
        spawn_t = clamp(self.spawn_anim / 30.0, 0.0, 1.0)
        ease_in = spawn_t * spawn_t * (3 - 2 * spawn_t)

        # Мигание в последние 2 секунды (120 кадров)
        warn = 1.0
        if self.lifetime < 120:
            warn = 0.5 + 0.5 * abs(math.sin(self.lifetime * 0.4))

        col = (130, 240, 150)
        # Свечение
        glow_r = int((40 + 8 * (0.5 + 0.5 * math.sin(frame * 0.12))) * ease_in)
        if glow_r > 4:
            draw_glow(surface, (cx, cy), glow_r, col, strength=0.55 * warn)

        # Внешнее вращающееся кольцо точек
        ring_r = int(20 * ease_in + 4 * math.sin(frame * 0.08))
        if ring_r > 4:
            n = 8
            for i in range(n):
                a = self.spin + i * (math.pi * 2 / n)
                px = cx + math.cos(a) * ring_r
                py = cy + math.sin(a) * ring_r
                pygame.draw.circle(surface, (200, 255, 220),
                                   (int(px), int(py)), 2)

        # Сама "коробочка"
        size = int(self.SPRITE_SIZE * ease_in)
        if size >= 4:
            rect = pygame.Rect(cx - size // 2, cy - size // 2, size, size)
            pygame.draw.rect(surface, (30, 80, 50), rect.inflate(4, 4),
                             border_radius=5)
            pygame.draw.rect(surface, (80, 200, 110), rect, border_radius=5)
            pygame.draw.rect(surface, (40, 130, 70), rect, 2, border_radius=5)
            # Белый медицинский крест
            cross_w = max(2, int(size * 0.22))
            cross_l = max(4, int(size * 0.7))
            pygame.draw.rect(surface, (255, 255, 255),
                             (cx - cross_w // 2, cy - cross_l // 2,
                              cross_w, cross_l))
            pygame.draw.rect(surface, (255, 255, 255),
                             (cx - cross_l // 2, cy - cross_w // 2,
                              cross_l, cross_w))


def check_is_move_forced(player, boss):
    p_center = pygame.Vector2(player.rect.center)
    for proj in boss.projectiles:
        pos = pygame.Vector2(proj.x, proj.y)
        if p_center.distance_to(pos) < 140:
            return True
    for laser in boss.lasers:
        if 0 < laser.charge_timer < 20:
            return True
    # Финальная фаза замаха дробовика тоже вынуждает реакцию
    if boss.state == "SHOTGUN_WINDUP" and boss.state_timer < 12:
        return True
    # Конец MELEE_WINDUP: превентивный даш из зоны удара — не «впустую».
    # Геометрия как у хитбокса (квадрат), а не круг.
    if boss.state == "MELEE_WINDUP" and boss.state_timer < 12:
        dx = player.rect.centerx - boss.rect.centerx
        dy = player.rect.centery - boss.rect.centery
        half = BOSS_MELEE_HALF
        if max(abs(dx), abs(dy)) <= half:
            return True
    if boss.state in ["RAM_ATTACK", "MELEE_ATTACK"]:
        b_center = pygame.Vector2(boss.rect.center)
        if p_center.distance_to(b_center) < 200:
            return True
    return False


def check_is_combat_active(boss):
    if boss.projectiles or boss.lasers:
        return True
    aggressive_states = ["SHOOT", "SHOTGUN", "SHOTGUN_WINDUP",
                         "MELEE_WINDUP", "MELEE_ATTACK",
                         "RAM_CHARGE", "RAM_ATTACK", "DASHING"]
    if boss.state in aggressive_states:
        return True
    return False


# =====================================================================
# БОСС
# =====================================================================
class Boss:
    def __init__(self, arena_rect, difficulty_key, collector):
        self.arena = arena_rect
        self.config = DIFFICULTY_SETTINGS[difficulty_key]
        self.rect = pygame.Rect(arena_rect.centerx - 35, arena_rect.top + 100, 70, 70)
        self.brain = PersistentBrain()
        self.predictor = Predictor(self.brain)
        self.collector = collector
        self.state = "IDLE"
        self.queue = []
        self.state_timer = 0
        self.state_timer_initial = 1
        self.dash_cooldown = 0
        self.dash_target = (0, 0)
        self.combos_initiated = 0
        self.combos_won = 0
        self.current_combo_hit = False
        self.hits_landed = 0
        self.current_combo_step = 0
        self.lasers = []
        self.projectiles = []
        self.energy = self.config["boss_energy"]
        self.max_energy = self.config["boss_energy"]
        self.last_state_change_time = time.time()
        self.recovery_factor = self.config["recovery_factor"]
        self.panic_counter_deque = deque(maxlen=5)
        # Визуал
        self.melee_hitbox = None
        self.energy_display = float(self.max_energy)
        self.shockwave_played = False
        self.shotgun_aim_angle = 0.0  # запоминается на старте SHOTGUN_WINDUP
        # Активная аптечка на поле — обновляется снаружи каждый кадр.
        # Используется тактической ИИ-веткой для выбора атак-«отрицателей».
        self.active_heal_pos = None

    def _set_state_timer(self, value):
        self.state_timer = int(value)
        self.state_timer_initial = max(1, int(value))

    def _ctx_categories(self, player):
        """Текущие категории контекста (HP / STAM / HEAL) для brain/aim."""
        return (
            hp_category(player.hp),
            stam_category(player.stamina),
            heal_category(self.active_heal_pos, player.rect),
        )

    def _shotgun_intent_angle(self, player):
        """Угол центра конуса дробовика без смещения предиктора (ветка денайя аптечки как в set_state)."""
        bcx, bcy = self.rect.centerx, self.rect.centery
        target_x = float(player.rect.centerx)
        target_y = float(player.rect.centery)
        if self.active_heal_pos is not None and player.hp < 95:
            hp_x, hp_y = self.active_heal_pos
            d_player = math.hypot(
                hp_x - player.rect.centerx, hp_y - player.rect.centery
            )
            d_boss = math.hypot(hp_x - self.rect.centerx, hp_y - self.rect.centery)
            if d_player < d_boss and d_player > 30:
                lead = clamp(0.45 + (60 - player.hp) / 200.0, 0.45, 0.85)
                target_x = player.rect.centerx + (hp_x - player.rect.centerx) * lead
                target_y = player.rect.centery + (hp_y - player.rect.centery) * lead
        return math.atan2(target_y - bcy, target_x - bcx)

    def calculate_evasion_urgency(
        self, attack_type, player, *, shoot_aim_offset=None, ram_aim_offset=None
    ):
        """Ургентность уклонения с учётом направления атаки (конус, луч, таран)."""
        dx = player.rect.centerx - self.rect.centerx
        dy = player.rect.centery - self.rect.centery
        dist = math.hypot(dx, dy)
        player_angle = math.atan2(dy, dx)

        if attack_type == "MELEE":
            half = BOSS_MELEE_HALF
            bcx, bcy = self.rect.centerx, self.rect.centery
            pcx, pcy = player.rect.centerx, player.rect.centery
            qx = clamp(pcx, bcx - half, bcx + half)
            qy = clamp(pcy, bcy - half, bcy + half)
            gap = math.hypot(pcx - qx, pcy - qy)
            if gap < 1.0:
                inset = min(half - abs(dx), half - abs(dy))
                return "CRITICAL" if inset >= 45 else "EDGE"
            return "EDGE" if gap <= 35 else "SAFE"

        if attack_type == "SHOTGUN":
            spread_half = 0.4  # fire_shotgun_projectiles: spread 0.8 rad
            intent = self._shotgun_intent_angle(player)
            angle_diff = abs(
                (player_angle - intent + math.pi) % (math.pi * 2) - math.pi
            )
            if angle_diff < spread_half + 0.12:
                if dist < 150:
                    return "CRITICAL"
                if dist < 400:
                    return "EDGE"
                return "SAFE"
            return "SAFE"

        if attack_type == "RAM":
            if ram_aim_offset is not None:
                ram_angle = math.atan2(dy, dx + ram_aim_offset)
            elif math.hypot(self.dash_target[0], self.dash_target[1]) > 0.01:
                ram_angle = math.atan2(self.dash_target[1], self.dash_target[0])
            else:
                ram_angle = player_angle
            angle_diff = abs(
                (player_angle - ram_angle + math.pi) % (math.pi * 2) - math.pi
            )
            if angle_diff < 0.3:
                if dist < 200:
                    return "CRITICAL"
                if dist < 500:
                    return "EDGE"
            return "SAFE"

        if attack_type == "SHOOT":
            if shoot_aim_offset is None:
                if dist < 200:
                    return "CRITICAL"
                if dist < 500:
                    return "EDGE"
                return "SAFE"
            bcx, bcy = self.rect.centerx, self.rect.centery
            px, py = player.rect.centerx, player.rect.centery
            ax = px + shoot_aim_offset
            ay = py
            bvx = ax - bcx
            bvy = ay - bcy
            blen = math.hypot(bvx, bvy)
            if blen < 1e-6:
                if dist < 200:
                    return "CRITICAL"
                if dist < 500:
                    return "EDGE"
                return "SAFE"
            ux, uy = bvx / blen, bvy / blen
            vx, vy = px - bcx, py - bcy
            perp = abs(vx * uy - vy * ux)
            if perp > 48:
                return "SAFE"
            if dist < 200:
                return "CRITICAL"
            if dist < 500:
                return "EDGE"
            return "SAFE"

        if attack_type == "DASH":
            if dist < 120:
                return "CRITICAL"
            if dist < 280:
                return "EDGE"
            return "SAFE"

        return "NORMAL"

    def update(self, player, heal_items=()):
        if player.dead:
            return
        # Обновляем «знание» боса о ближайшей живой аптечке на поле.
        self.active_heal_pos = None
        for h in heal_items:
            if not h.done:
                self.active_heal_pos = (h.x, h.y)
                break
        if player.dash_started_this_frame:
            self.panic_counter_deque.append(time.time())
        is_panicking = False
        if len(self.panic_counter_deque) >= 3:
            if time.time() - self.panic_counter_deque[0] < 2.0:
                is_panicking = True

        current_time = time.time()
        if current_time - self.last_state_change_time > 5.0 and self.state != "TIRED":
            self.state = "RECOVERY"
            self._set_state_timer(10)
            self.last_state_change_time = current_time
            self.brain.finalize_prediction(self.collector)
            self.collector.set_context("IDLE")

        for laser in self.lasers[:]:
            laser.update(player, self)
            if laser.done:
                self.lasers.remove(laser)
        for proj in self.projectiles[:]:
            proj.update(player, self, self.arena)
            if proj.done:
                self.projectiles.remove(proj)

        if self.dash_cooldown > 0:
            self.dash_cooldown -= 1

        if self.state == "TIRED":
            self.collector.metrics_paused = True
            self.energy += self.config["energy_regen"]
            self.collector.set_context("IDLE")
            if self.energy >= self.max_energy:
                self.state = "IDLE"
                self.energy = self.max_energy
                self.collector.metrics_paused = False
            return

        elif self.state == "IDLE":
            self.collector.set_context("IDLE")
            if self.energy <= 0:
                self.collector.metrics_paused = True
                self.state = "TIRED"
                self.last_state_change_time = current_time
                self.brain.finalize_prediction(self.collector)
                return

            if self.queue:
                if self.config["adaptive"]:
                    self.adapt_queue_to_reality(player, is_panicking)

                next_action = self.queue.pop(0)
                self.current_combo_step += 1

                dx = player.rect.centerx - self.rect.centerx
                dy = player.rect.centery - self.rect.centery
                dist = math.hypot(dx, dy)

                if next_action in ["MELEE_WINDUP", "MELEE", "SHOOT", "SHOTGUN", "RAM_CHARGE", "RAM"]:
                    atk_key = next_action.split("_")[0]
                    self.predictor.record_attack_use(atk_key)

                    zone = self.predictor.get_spatial_context(player.rect, self.arena)
                    hp_cat, stam_cat, heal_cat = self._ctx_categories(player)
                    if atk_key == "SHOOT":
                        off_geom = self.predictor.get_aim_offset(
                            "SHOOT", dist, player.move_state_history, zone,
                            999, self.current_combo_step,
                            hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                            urgency_cat="EDGE",
                        )
                        urgency = self.calculate_evasion_urgency(
                            atk_key, player, shoot_aim_offset=off_geom
                        )
                    elif atk_key == "RAM":
                        off_geom = self.predictor.get_aim_offset(
                            "RAM", dist, player.move_state_history, zone,
                            self.config["ram_speed"], self.current_combo_step,
                            hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                            urgency_cat="EDGE",
                        )
                        urgency = self.calculate_evasion_urgency(
                            atk_key, player, ram_aim_offset=off_geom
                        )
                    else:
                        urgency = self.calculate_evasion_urgency(atk_key, player)

                    self.brain.record_attack_start(
                        atk_key, dist, player.move_state_history,
                        self.current_combo_step, zone,
                        hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                        urgency_cat=urgency,
                    )
                    # Запомним прогноз ДО того как любой код вызовет
                    # predict_reaction повторно (это важно для метрики).
                    self.brain.predict_reaction(
                        atk_key, dist, list(player.move_state_history),
                        self.current_combo_step, zone,
                        hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                        urgency_cat=urgency,
                    )
                    self.collector.start_attack_timer()

                    dist_cat = "MID"
                    if dist < 250:
                        dist_cat = "NEAR"
                    elif dist > 550:
                        dist_cat = "FAR"
                    self.collector.set_context(f"{atk_key}_{dist_cat}")

                self.set_state(next_action, player)
                self.last_state_change_time = current_time
                return

            self.generate_new_combo(player, is_panicking)
            self.current_combo_step = 0

        elif self.state == "DASHING":
            speed = 35
            self.rect.x += self.dash_target[0] * speed
            self.rect.y += self.dash_target[1] * speed
            self.rect.clamp_ip(self.arena)
            FX.particles.trail(self.rect.centerx, self.rect.centery,
                               BOSS_DASH_COL, count=3, vx_jitter=2, vy_jitter=2, life=20, size=5)
            self.state_timer -= 1
            if self.state_timer <= 0:
                self.state = "RECOVERY"
                self._set_state_timer(15)
                self.last_state_change_time = current_time
                self.brain.finalize_prediction(self.collector)

        elif self.state == "RAM_CHARGE":
            self.state_timer -= 1
            lock_time = 12
            if self.state_timer > lock_time:
                dx = player.rect.centerx - self.rect.centerx
                dy = player.rect.centery - self.rect.centery
                dist = math.hypot(dx, dy)

                zone = self.predictor.get_spatial_context(player.rect, self.arena)
                hp_cat, stam_cat, heal_cat = self._ctx_categories(player)
                off_geom = self.predictor.get_aim_offset(
                    "RAM", dist, player.move_state_history,
                    zone, self.config["ram_speed"], self.current_combo_step,
                    hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                    urgency_cat="EDGE",
                )
                urgency = self.calculate_evasion_urgency(
                    "RAM", player, ram_aim_offset=off_geom
                )
                offset = self.predictor.get_aim_offset(
                    "RAM", dist, player.move_state_history,
                    zone, self.config["ram_speed"], self.current_combo_step,
                    hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                    urgency_cat=urgency,
                )

                target_x = dx + offset
                target_y = dy
                norm = math.hypot(target_x, target_y)
                if norm == 0:
                    norm = 1
                self.dash_target = (target_x / norm, target_y / norm)

            # FX-частицы накопления у боса
            FX.particles.trail(
                self.rect.centerx + random.uniform(-25, 25),
                self.rect.centery + random.uniform(-25, 25),
                BOSS_RAM_CHARGE_COL, count=1, vx_jitter=0.5, vy_jitter=0.5,
                life=14, size=3
            )

            if self.state_timer <= 0:
                self.state = "RAM_ATTACK"
                self._set_state_timer(int(25 * self.recovery_factor))
                self.energy -= 20
                self.last_state_change_time = current_time
                FX.shake.trigger(5, 8)

        elif self.state == "RAM_ATTACK":
            speed = self.config["ram_speed"]
            self.rect.x += self.dash_target[0] * speed
            self.rect.y += self.dash_target[1] * speed
            self.rect.clamp_ip(self.arena)
            # Хвост огня
            FX.particles.trail(self.rect.centerx, self.rect.centery,
                               BOSS_RAM_ATTACK_COL, count=3,
                               vx_jitter=1.8, vy_jitter=1.8, life=22, size=6)
            if self.rect.colliderect(player.rect):
                dmg = 30 * self.config["damage_mult"]
                if player.take_damage(dmg):
                    self.hits_landed += 1
                    self.current_combo_hit = True
                    self.predictor.record_attack_hit("RAM")
                    self.state = "RECOVERY"
                    self._set_state_timer(int(20 * self.recovery_factor))
                    self.last_state_change_time = current_time
                    self.brain.finalize_prediction(self.collector)
                    return
            self.state_timer -= 1
            if self.state_timer <= 0:
                self.state = "RECOVERY"
                self._set_state_timer(int(10 * self.recovery_factor))
                self.last_state_change_time = current_time
                self.brain.finalize_prediction(self.collector)

        elif self.state == "SHOOT":
            self.fire_laser_single(player)
            self.energy -= 15
            self.state = "RECOVERY"
            self._set_state_timer(int(25 * self.recovery_factor))
            self.last_state_change_time = current_time
            self.brain.finalize_prediction(self.collector)

        elif self.state == "SHOTGUN_WINDUP":
            self.state_timer -= 1
            # Частицы накопления — стягиваются к центру босса в стороне прицеливания
            if self.state_timer % 2 == 0:
                jitter = random.uniform(-0.5, 0.5)
                ang_back = self.shotgun_aim_angle + math.pi + jitter
                spawn_dist = random.uniform(40, 70)
                px = self.rect.centerx + math.cos(ang_back) * 0  # частицы идут от ствола
                py = self.rect.centery + math.sin(ang_back) * 0
                # Позиция чуть смещена в сторону цели, скорость — навстречу
                ang_aim = self.shotgun_aim_angle + jitter
                start_x = self.rect.centerx + math.cos(ang_aim) * spawn_dist
                start_y = self.rect.centery + math.sin(ang_aim) * spawn_dist
                FX.particles.list.append(Particle(
                    start_x, start_y,
                    -math.cos(ang_aim) * random.uniform(1.5, 2.5),
                    -math.sin(ang_aim) * random.uniform(1.5, 2.5),
                    life=18, size=random.uniform(3, 4),
                    color=PROJECTILE_COL, glow=True, drag=0.92
                ))
            if self.state_timer <= 0:
                self.fire_shotgun_projectiles(player, base_angle=self.shotgun_aim_angle)
                self.energy -= 20
                self.state = "RECOVERY"
                self._set_state_timer(int(30 * self.recovery_factor))
                self.last_state_change_time = current_time
                self.brain.finalize_prediction(self.collector)

        elif self.state == "MELEE_WINDUP":
            self.state_timer -= 1
            if self.state_timer > 5:
                dx = player.rect.centerx - self.rect.centerx
                dy = player.rect.centery - self.rect.centery
                dist = math.hypot(dx, dy)
                if dist > 0:
                    self.rect.x += (dx / dist) * 2
                    self.rect.y += (dy / dist) * 2
                    self.rect.clamp_ip(self.arena)
            if self.state_timer <= 0:
                self.state = "MELEE_ATTACK"
                self._set_state_timer(int(15 * self.recovery_factor))
                self.energy -= 25
                h = BOSS_MELEE_HALF
                self.melee_hitbox = pygame.Rect(
                    self.rect.centerx - h, self.rect.centery - h, 2 * h, 2 * h
                )
                self.shockwave_played = False
                self.last_state_change_time = current_time
                # FX вспышки удара
                FX.shake.trigger(8, 14)
                FX.flash.trigger(60, (255, 80, 100))
                FX.particles.burst(self.rect.centerx, self.rect.centery,
                                   count=24, color=(255, 80, 100),
                                   speed=6, life=24, size=5)

        elif self.state == "MELEE_ATTACK":
            self.state_timer -= 1
            if self.melee_hitbox and self.melee_hitbox.colliderect(player.rect):
                dmg = 25 * self.config["damage_mult"] * self.config.get("melee_scale", 1.0)
                if player.take_damage(dmg):
                    self.hits_landed += 1
                    self.current_combo_hit = True
                    self.predictor.record_attack_hit("MELEE")
                self.melee_hitbox = None
            if self.state_timer <= 0:
                self.state = "RECOVERY"
                self._set_state_timer(int(15 * self.recovery_factor))
                self.last_state_change_time = current_time
                self.brain.finalize_prediction(self.collector)

        elif self.state == "RECOVERY":
            self.state_timer -= 1
            if self.state_timer <= 0:
                self.state = "IDLE"
                self.last_state_change_time = current_time
                self.collector.set_context("IDLE")
            dx = player.rect.centerx - self.rect.centerx
            dy = player.rect.centery - self.rect.centery
            dist = math.hypot(dx, dy)
            if dist > 300:
                self.rect.x += (dx / dist) * 1.5
                self.rect.y += (dy / dist) * 1.5
                self.rect.clamp_ip(self.arena)

    def adapt_queue_to_reality(self, player, is_panicking):
        if not self.queue:
            return
        if is_panicking and self.queue[0] in ["SHOOT", "RAM_CHARGE"]:
            self.queue[0] = "SHOTGUN"
            return
        next_move = self.queue[0]
        dx = player.rect.centerx - self.rect.centerx
        dy = player.rect.centery - self.rect.centery
        dist = math.hypot(dx, dy)
        zone = self.predictor.get_player_zone(player.rect, self.arena)
        if zone == "WALL" and next_move == "DASHING":
            self.queue[0] = "MELEE_WINDUP"
            return
        if next_move == "RAM_CHARGE":
            if zone == "WALL" or dist < 100:
                self.queue[0] = "MELEE_WINDUP"
                return

    def generate_new_combo(self, player, is_panicking):
        if self.combos_initiated > 0 and self.current_combo_hit:
            self.combos_won += 1
        self.combos_initiated += 1
        self.current_combo_hit = False
        self.queue = []
        if not self.config["adaptive"]:
            for _ in range(self.config["combo_length"]):
                self.queue.append(random.choice(["SHOOT", "SHOTGUN", "MELEE_WINDUP", "RAM_CHARGE"]))
            return
        for _ in range(self.config["combo_length"]):
            tactical_move = self.predictor.get_tactical_attack(
                player.rect, self.rect, player.stamina,
                heal_pos=self.active_heal_pos, player_hp=player.hp
            )
            if tactical_move == "MELEE":
                tactical_move = "MELEE_WINDUP"
            elif tactical_move == "RAM":
                tactical_move = "RAM_CHARGE"
            if is_panicking and tactical_move == "SHOOT":
                if random.random() < 0.7:
                    tactical_move = "SHOTGUN"
            self.queue.append(tactical_move)
        dist = math.hypot(player.rect.centerx - self.rect.centerx,
                          player.rect.centery - self.rect.centery)
        if dist > 300 and random.random() < 0.3:
            self.queue.insert(0, "DASHING")
        if len(self.queue) > 10:
            self.queue = self.queue[:10]

    def set_state(self, new_state, player):
        if new_state == "MELEE":
            new_state = "MELEE_WINDUP"
        if new_state == "RAM":
            new_state = "RAM_CHARGE"
        if new_state == "SHOTGUN":
            new_state = "SHOTGUN_WINDUP"

        dx = player.rect.centerx - self.rect.centerx
        dy = player.rect.centery - self.rect.centery
        dist = math.hypot(dx, dy)

        if new_state == "MELEE_WINDUP" and dist > 160:
            if random.random() < 0.5:
                new_state = "RAM_CHARGE"
            else:
                new_state = "DASHING"
        self.state = new_state
        if new_state == "DASHING":
            self._set_state_timer(int(15 * self.recovery_factor))
            self.dash_cooldown = 60
            zone = self.predictor.get_spatial_context(player.rect, self.arena)
            hp_cat, stam_cat, heal_cat = self._ctx_categories(player)
            urgency = self.calculate_evasion_urgency("DASH", player)
            offset = self.predictor.get_aim_offset(
                "DASH", dist, player.move_state_history,
                zone, 35, self.current_combo_step,
                hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                urgency_cat=urgency,
            )
            target_x = dx + offset
            target_y = dy
            norm = math.hypot(target_x, target_y)
            if norm == 0:
                norm = 1
            self.dash_target = (target_x / norm, target_y / norm)
        elif new_state == "MELEE_WINDUP":
            self._set_state_timer(int(25 * self.recovery_factor))
        elif new_state == "RAM_CHARGE":
            self._set_state_timer(int(40 * self.recovery_factor))
        elif new_state == "SHOTGUN_WINDUP":
            # Длина "замаха" — масштабируется с recovery_factor (на HARD быстрее).
            self._set_state_timer(max(14, int(28 * self.recovery_factor)))
            # Фиксируем угол прицеливания на момент начала замаха,
            # чтобы конус-телеграф совпадал с реальным выстрелом.
            zone = self.predictor.get_spatial_context(player.rect, self.arena)
            hp_cat, stam_cat, heal_cat = self._ctx_categories(player)
            urgency = self.calculate_evasion_urgency("SHOTGUN", player)
            offset = self.predictor.get_aim_offset(
                "SHOTGUN", dist, player.move_state_history,
                zone, self.config["projectile_speed"], self.current_combo_step,
                hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                urgency_cat=urgency,
            )

            # === Денайер аптечки ===
            # Если на поле живая аптечка и игрок собирается до неё добежать
            # (HP не максимально, аптечка ближе к нему чем к нам),
            # вместо обычного прицеливания на игрока стреляем по линии
            # «игрок → аптечка». Это перекрывает коридор подхода.
            target_x = player.rect.centerx + offset
            target_y = player.rect.centery
            if (self.active_heal_pos is not None and player.hp < 95):
                hp_x, hp_y = self.active_heal_pos
                d_player = math.hypot(hp_x - player.rect.centerx,
                                      hp_y - player.rect.centery)
                d_boss = math.hypot(hp_x - self.rect.centerx,
                                    hp_y - self.rect.centery)
                if d_player < d_boss and d_player > 30:
                    # Точка чуть ближе к аптечке, чем игрок —
                    # игрок добежит к этой точке если рванёт за хилом.
                    lead = clamp(0.45 + (60 - player.hp) / 200.0, 0.45, 0.85)
                    target_x = (player.rect.centerx +
                                (hp_x - player.rect.centerx) * lead)
                    target_y = (player.rect.centery +
                                (hp_y - player.rect.centery) * lead)

            self.shotgun_aim_angle = math.atan2(
                target_y - self.rect.centery,
                target_x - self.rect.centerx
            )

    def fire_laser_single(self, player):
        dx = player.rect.centerx - self.rect.centerx
        dy = player.rect.centery - self.rect.centery
        dist = math.hypot(dx, dy)

        zone = self.predictor.get_spatial_context(player.rect, self.arena)
        hp_cat, stam_cat, heal_cat = self._ctx_categories(player)
        off_geom = self.predictor.get_aim_offset(
            "SHOOT", dist, player.move_state_history,
            zone, 999, self.current_combo_step,
            hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
            urgency_cat="EDGE",
        )
        urgency = self.calculate_evasion_urgency(
            "SHOOT", player, shoot_aim_offset=off_geom
        )
        offset = self.predictor.get_aim_offset(
            "SHOOT", dist, player.move_state_history,
            zone, 999, self.current_combo_step,
            hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
            urgency_cat=urgency,
        )

        aim_x = player.rect.centerx + offset
        aim_y = player.rect.centery
        self.lasers.append(LaserBeam(self.rect.center, (aim_x, aim_y),
                                     self.config["laser_charge"], "SHOOT",
                                     self.config["damage_mult"]))

    def fire_shotgun_projectiles(self, player, base_angle=None):
        if base_angle is None:
            # Старая логика — на случай если кто-то вызовет напрямую.
            dx = player.rect.centerx - self.rect.centerx
            dy = player.rect.centery - self.rect.centery
            dist = math.hypot(dx, dy)
            zone = self.predictor.get_spatial_context(player.rect, self.arena)
            hp_cat, stam_cat, heal_cat = self._ctx_categories(player)
            urgency = self.calculate_evasion_urgency("SHOTGUN", player)
            offset = self.predictor.get_aim_offset(
                "SHOTGUN", dist, player.move_state_history,
                zone, self.config["projectile_speed"], self.current_combo_step,
                hp_cat=hp_cat, stam_cat=stam_cat, heal_cat=heal_cat,
                urgency_cat=urgency,
            )
            base_angle = math.atan2(
                player.rect.centery - self.rect.centery,
                (player.rect.centerx + offset) - self.rect.centerx
            )
        spread = 0.8
        start_angle = base_angle - (spread / 2)
        count = 12
        step = spread / (count - 1)
        for i in range(count):
            angle = start_angle + (i * step)
            self.projectiles.append(Projectile(self.rect.centerx, self.rect.centery,
                                               angle, self.config["projectile_speed"],
                                               self.config["damage_mult"]))
        FX.shake.trigger(6, 10)
        FX.flash.trigger(50, (255, 160, 80))
        FX.particles.burst(self.rect.centerx, self.rect.centery,
                           count=24, color=PROJECTILE_COL, speed=6, life=22, size=4,
                           spread_angle=spread + 0.4, base_angle=base_angle)

    # ----------------- РИСОВАНИЕ -----------------
    def draw(self, surface, frame=0):
        # Лазеры
        for laser in self.lasers:
            laser.draw(surface)
        # Снаряды
        for proj in self.projectiles:
            proj.draw(surface)

        # Telegraph для ближнего боя (под телом)
        if self.state == "MELEE_WINDUP":
            self._draw_melee_telegraph(surface)
        # Telegraph для дробовика (под телом)
        if self.state == "SHOTGUN_WINDUP":
            self._draw_shotgun_telegraph(surface)

        # Тело
        self._draw_body(surface, frame)

        # Энергия (UI боса)
        self._draw_energy_bar(surface)

        # Шок-волна на старте удара
        if self.state == "MELEE_ATTACK":
            self._draw_melee_shockwave(surface)

    def _draw_body(self, surface, frame):
        cx, cy = self.rect.center
        # Цвет тела по состоянию
        if self.state == "TIRED":
            body_col = BOSS_TIRED_COL
            core_col = (180, 180, 220)
        elif self.state == "DASHING":
            body_col = BOSS_DASH_COL
            core_col = (255, 255, 255)
        elif self.state == "MELEE_WINDUP":
            body_col = (255, 70, 70)
            core_col = (255, 240, 240)
        elif self.state == "RAM_CHARGE":
            lock_time = 12
            if self.state_timer <= lock_time:
                body_col = BOSS_RAM_LOCK_COL
            else:
                body_col = BOSS_RAM_CHARGE_COL
            core_col = (255, 230, 180)
        elif self.state == "RAM_ATTACK":
            body_col = BOSS_RAM_ATTACK_COL
            core_col = (255, 240, 200)
        elif self.state == "MELEE_ATTACK":
            body_col = (255, 240, 240)
            core_col = (255, 255, 255)
        elif self.state == "SHOTGUN_WINDUP":
            # К концу замаха цвет становится ярче — "загорается" дуло
            progress = clamp(1.0 - (self.state_timer / max(1, self.state_timer_initial)), 0.0, 1.0)
            body_col = lerp_color(BOSS_COL, (255, 170, 60), 0.5 + 0.5 * progress)
            core_col = lerp_color(BOSS_CORE_COL, (255, 240, 180), progress)
        else:
            body_col = BOSS_COL
            core_col = BOSS_CORE_COL

        # Аура (additive)
        aura_r = 70 + int(10 * (0.5 + 0.5 * math.sin(frame * 0.06)))
        if self.state in ("RAM_CHARGE", "MELEE_WINDUP", "SHOTGUN_WINDUP"):
            aura_r += 18
        draw_glow(surface, (cx, cy), aura_r, body_col)

        # Основной восьмиугольник
        half = self.rect.width // 2
        chamfer = 14
        points = [
            (cx - half, cy - half + chamfer),
            (cx - half + chamfer, cy - half),
            (cx + half - chamfer, cy - half),
            (cx + half, cy - half + chamfer),
            (cx + half, cy + half - chamfer),
            (cx + half - chamfer, cy + half),
            (cx - half + chamfer, cy + half),
            (cx - half, cy + half - chamfer),
        ]
        # Тёмная заливка
        pygame.draw.polygon(surface, BOSS_DARK, points)
        # Цветная "обмотка"
        pygame.draw.polygon(surface, body_col, points, 6)

        # Внутренние диагональные акценты
        accent = lerp_color(body_col, (0, 0, 0), 0.4)
        pygame.draw.line(surface, accent,
                         (cx - half + chamfer + 6, cy - half + 6),
                         (cx + half - chamfer - 6, cy - half + 6), 3)
        pygame.draw.line(surface, accent,
                         (cx - half + chamfer + 6, cy + half - 6),
                         (cx + half - chamfer - 6, cy + half - 6), 3)

        # Глаз/сердечник в центре
        eye_pulse = 0.5 + 0.5 * math.sin(frame * 0.18)
        eye_r = int(11 + 3 * eye_pulse)
        # Внешнее свечение глаза
        draw_glow(surface, (cx, cy), 28, core_col)
        pygame.draw.circle(surface, core_col, (cx, cy), eye_r)
        # Зрачок (тёмный)
        pygame.draw.circle(surface, (40, 0, 0), (cx, cy), max(1, int(eye_r * 0.55)))
        # Блик
        pygame.draw.circle(surface, (255, 255, 255), (cx - 3, cy - 3), 2)

    def _draw_energy_bar(self, surface):
        # Сглаживание значения для приятной анимации
        self.energy_display += (self.energy - self.energy_display) * 0.18

        bar_w = self.rect.width
        bar_x = self.rect.x
        bar_y = self.rect.y - 14
        # Подложка
        pygame.draw.rect(surface, (30, 30, 30), (bar_x - 1, bar_y - 1, bar_w + 2, 7),
                         border_radius=3)
        pygame.draw.rect(surface, (60, 50, 30), (bar_x, bar_y, bar_w, 5), border_radius=2)
        # Энергия
        if self.max_energy > 0:
            ratio = max(0, min(1, self.energy_display / self.max_energy))
            pygame.draw.rect(surface, (255, 200, 0),
                             (bar_x, bar_y, int(bar_w * ratio), 5), border_radius=2)
            # Тонкий хайлайт сверху
            pygame.draw.rect(surface, (255, 240, 160),
                             (bar_x, bar_y, int(bar_w * ratio), 2), border_radius=2)

    def _draw_melee_telegraph(self, surface):
        cx, cy = self.rect.center
        half = BOSS_MELEE_HALF
        side = 2 * half
        # Прогресс готовности
        progress = 1.0 - (self.state_timer / max(1, self.state_timer_initial))
        progress = clamp(progress, 0.0, 1.0)
        # Квадрат совпадает с pygame.Rect хитбокса удара (не круг — иначе углы
        # квадрата наносят урон вне нарисованной зоны).
        s = pygame.Surface((side, side), pygame.SRCALPHA)
        fill_alpha = int(60 + 80 * progress)
        inner = max(1, int(side * progress))
        off = (side - inner) // 2
        pygame.draw.rect(s, (255, 50, 50, fill_alpha), (off, off, inner, inner))
        pygame.draw.rect(s, (255, 80, 80, 200), (0, 0, side, side), 3)
        rot = pygame.time.get_ticks() * 0.005
        for i in range(12):
            a = rot + i * (math.pi * 2 / 12)
            x1 = half + math.cos(a) * (half - 14)
            y1 = half + math.sin(a) * (half - 14)
            x2 = half + math.cos(a) * (half - 4)
            y2 = half + math.sin(a) * (half - 4)
            pygame.draw.line(s, (255, 200, 200, 150), (x1, y1), (x2, y2), 2)
        surface.blit(s, (cx - half, cy - half))

    def _draw_melee_shockwave(self, surface):
        cx, cy = self.rect.center
        # Анимация по state_timer; внешний радиус к концу — до угла квадратного хитбокса
        progress = 1.0 - (self.state_timer / max(1, self.state_timer_initial))
        progress = clamp(progress, 0.0, 1.0)
        r_max = int(BOSS_MELEE_HALF * math.sqrt(2.0))
        radius = int(40 + (r_max - 40) * progress)
        alpha = int(220 * (1.0 - progress))
        s = pygame.Surface((radius * 2 + 20, radius * 2 + 20), pygame.SRCALPHA)
        c = (radius + 10, radius + 10)
        pygame.draw.circle(s, (255, 255, 255, alpha), c, radius, 6)
        pygame.draw.circle(s, (255, 200, 200, alpha // 2), c, max(1, radius - 8), 3)
        surface.blit(s, (cx - c[0], cy - c[1]))

    def _draw_shotgun_telegraph(self, surface):
        """Конус-телеграф для дробовика: показывает зону поражения и
        наполняется по мере замаха."""
        cx, cy = self.rect.center
        progress = clamp(1.0 - (self.state_timer / max(1, self.state_timer_initial)),
                         0.0, 1.0)

        base_angle = self.shotgun_aim_angle
        spread = 0.8  # совпадает с реальным разбросом выстрела
        cone_length = 1100  # достаточно, чтобы перекрыть всю арену

        # Полигон конуса
        n = 18
        points = [(cx, cy)]
        for i in range(n + 1):
            t = i / n
            a = base_angle - spread / 2 + t * spread
            x = cx + math.cos(a) * cone_length
            y = cy + math.sin(a) * cone_length
            points.append((x, y))

        # Заливка: едва видна в начале, ярче к концу замаха
        cone_surf = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
        fill_alpha = int(28 + 60 * progress)
        pygame.draw.polygon(cone_surf, (255, 130, 30, fill_alpha), points)
        surface.blit(cone_surf, (0, 0))

        # Контурные линии конуса (две границы) — становятся ярче
        edge_alpha = int(120 + 110 * progress)
        edge_surf = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
        for end_t in (0.0, 1.0):
            a = base_angle - spread / 2 + end_t * spread
            ex = cx + math.cos(a) * cone_length
            ey = cy + math.sin(a) * cone_length
            pygame.draw.line(edge_surf, (255, 200, 100, edge_alpha),
                             (cx, cy), (ex, ey), 2)
        surface.blit(edge_surf, (0, 0))

        # Нанизанные искры по краям конуса (мигают/движутся)
        scroll = pygame.time.get_ticks() * 0.18
        for end_t in (0.0, 1.0):
            a = base_angle - spread / 2 + end_t * spread
            for k in range(6):
                d = ((k * 70 + scroll) % 480) + 60
                if d > cone_length:
                    continue
                px = cx + math.cos(a) * d
                py = cy + math.sin(a) * d
                pygame.draw.circle(surface, (255, 220, 130), (int(px), int(py)),
                                   max(1, int(2 + 2 * progress)))

        # "Дуло" — растущее свечение у самого босса в направлении выстрела
        muzzle_dist = 32 + int(10 * progress)
        mx = cx + math.cos(base_angle) * muzzle_dist
        my = cy + math.sin(base_angle) * muzzle_dist
        glow_r = int(18 + 26 * progress)
        draw_glow(surface, (mx, my), glow_r,
                  lerp_color((255, 130, 30), (255, 240, 180), progress),
                  strength=0.6 + 0.3 * progress)
        pygame.draw.circle(
            surface,
            lerp_color((255, 160, 50), (255, 250, 220), progress),
            (int(mx), int(my)), max(2, int(3 + 5 * progress))
        )


# =====================================================================
# UI
# =====================================================================
def draw_panel(surface, rect, fill=(15, 18, 30, 200), border=(80, 110, 170), radius=10, border_w=2):
    s = pygame.Surface((rect.width, rect.height), pygame.SRCALPHA)
    pygame.draw.rect(s, fill, s.get_rect(), border_radius=radius)
    pygame.draw.rect(s, border, s.get_rect(), border_w, border_radius=radius)
    surface.blit(s, rect.topleft)


def draw_progress_bar(surface, x, y, w, h, ratio, fill_color, bg_color=(40, 40, 50),
                      border_color=(180, 200, 230), label=None, font=None,
                      label_color=(230, 230, 240), glow=True):
    ratio = clamp(ratio, 0.0, 1.0)
    pygame.draw.rect(surface, bg_color, (x, y, w, h), border_radius=h // 2)
    fill_w = int(w * ratio)
    if fill_w > 0:
        if glow:
            draw_glow(surface, (x + fill_w, y + h // 2), h + 6, fill_color)
        pygame.draw.rect(surface, fill_color, (x, y, fill_w, h), border_radius=h // 2)
        # хайлайт сверху
        hi_h = max(2, h // 3)
        hi_surf = pygame.Surface((fill_w, hi_h), pygame.SRCALPHA)
        pygame.draw.rect(hi_surf, (255, 255, 255, 60), hi_surf.get_rect(),
                         border_radius=hi_h // 2)
        surface.blit(hi_surf, (x, y + 1))
    pygame.draw.rect(surface, border_color, (x, y, w, h), 2, border_radius=h // 2)
    if label and font:
        text = font.render(label, True, label_color)
        surface.blit(text, (x + w // 2 - text.get_width() // 2,
                            y + h // 2 - text.get_height() // 2))


def draw_hud(screen, fonts, player, boss, collector, selected_diff, screen_w, screen_h,
             elapsed_sec=0.0, next_milestone_sec=180.0):
    # Верхняя HP-полоса игрока
    hp_w, hp_h = 460, 22
    hp_x = screen_w // 2 - hp_w // 2
    hp_y = 36

    # Ratio со сглаженным значением
    hp_ratio = clamp(player.hp_display / 100.0, 0.0, 1.0)

    # Цвет HP меняется
    hp_color = lerp_color((220, 50, 50), (90, 220, 100), hp_ratio)
    # Подложка-панель
    panel_rect = pygame.Rect(hp_x - 12, hp_y - 10, hp_w + 24, hp_h + 22)
    draw_panel(screen, panel_rect, fill=(8, 10, 20, 200), border=(80, 110, 170))
    draw_progress_bar(screen, hp_x, hp_y, hp_w, hp_h, hp_ratio, hp_color,
                      bg_color=(35, 12, 16), border_color=(180, 200, 230))
    # Числа HP
    hp_text = fonts["ui"].render(f"HP  {int(player.hp_display)} / 100", True, (240, 240, 240))
    screen.blit(hp_text, (hp_x + hp_w // 2 - hp_text.get_width() // 2,
                          hp_y + hp_h // 2 - hp_text.get_height() // 2))

    # Стамина
    st_y = hp_y + hp_h + 6
    st_ratio = clamp(player.stamina / player.stamina_max, 0.0, 1.0)
    draw_progress_bar(screen, hp_x, st_y, hp_w, 8, st_ratio,
                      fill_color=DASH_COL, bg_color=(15, 25, 40),
                      border_color=(80, 130, 200), glow=False)

    # Таймер выживания + прогресс до рубежа
    timer_y = st_y + 10
    elapsed_int = int(elapsed_sec)
    # Сколько осталось до следующего рубежа
    remaining = max(0.0, next_milestone_sec - elapsed_sec)
    rem_int = int(remaining)
    minutes = rem_int // 60
    seconds = rem_int % 60
    timer_label = f"NEXT MILESTONE  {minutes}:{seconds:02d}"
    elapsed_min = elapsed_int // 60
    elapsed_sec_part = elapsed_int % 60
    elapsed_label = f"SURVIVED  {elapsed_min}:{elapsed_sec_part:02d}"

    # Прогресс-бар следующего рубежа (цвет зависит от близости к финишу)
    milestone_interval = 180.0
    progress_in_segment = clamp(
        1.0 - (remaining / max(0.001, milestone_interval)), 0.0, 1.0
    )
    if progress_in_segment > 0.85:
        bar_col = (140, 220, 255)
    elif progress_in_segment > 0.5:
        bar_col = (200, 220, 130)
    else:
        bar_col = (130, 180, 220)
    draw_progress_bar(
        screen, hp_x, timer_y, hp_w, 6, progress_in_segment,
        fill_color=bar_col, bg_color=(15, 22, 35),
        border_color=(60, 90, 140), glow=False
    )

    # Подписи рядом с прогресс-баром
    text_l = fonts["ui_small"].render(elapsed_label, True, (170, 200, 230))
    text_r = fonts["ui_small"].render(timer_label, True, (170, 200, 230))
    screen.blit(text_l, (hp_x, timer_y + 2))
    screen.blit(text_r, (hp_x + hp_w - text_r.get_width(), timer_y + 2))

    # Левая панель: режим/AI-метрики
    info_x, info_y = 24, 24
    info_w = 290
    lines = [f"MODE  {selected_diff}"]
    diff_color_map = {"EASY": (100, 230, 130), "MEDIUM": (240, 220, 100), "HARD": (240, 90, 90)}
    if selected_diff != "EASY":
        stats = collector.get_statistics()
        combat_rate = (boss.combos_won / boss.combos_initiated * 100) if boss.combos_initiated > 0 else 0
        # Per-attack: % атак, в которых прогноз совпал хоть раз.
        lines.append(f"AI ATTACK    {stats.get('Accuracy_Percent', 0)}%")
        # Per-frame: покадровая точность (более честная картина).
        lines.append(f"AI FRAME     {stats.get('Accuracy_Frame_Pct', 0)}%")
        lines.append(f"COMBAT RATE  {combat_rate:.1f}%")
        lines.append(f"ENTROPY      {stats.get('Clean_Entropy', 0)}")
        lines.append(f"DASH EFF     {stats.get('Dash_Efficiency_Pct', 0)}%")
        # Аптечки: подобрано / всего появилось.
        total_heals = (stats.get('Heals_Picked', 0)
                       + stats.get('Heals_Denied', 0))
        lines.append(f"HEALS        {stats.get('Heals_Picked', 0)}/{total_heals}")
        lines.append(f"DAMAGE TAKEN  {stats.get('Damage_Taken', 0)}")

    info_h = 22 + len(lines) * 22
    panel = pygame.Rect(info_x, info_y, info_w, info_h)
    draw_panel(screen, panel, fill=(8, 10, 20, 200), border=(70, 100, 160))

    yy = info_y + 12
    for i, line in enumerate(lines):
        if i == 0:
            # mode highlight
            mode_label = fonts["ui"].render("MODE", True, (160, 180, 220))
            screen.blit(mode_label, (info_x + 14, yy))
            mode_value = fonts["ui"].render(selected_diff, True,
                                            diff_color_map.get(selected_diff, (220, 220, 220)))
            screen.blit(mode_value, (info_x + info_w - mode_value.get_width() - 14, yy))
        else:
            label, _, value = line.partition("  ")
            text_l = fonts["ui_small"].render(label.strip(), True, (160, 180, 220))
            screen.blit(text_l, (info_x + 14, yy))
            text_v = fonts["ui_small"].render(value.strip(), True, (230, 230, 240))
            screen.blit(text_v, (info_x + info_w - text_v.get_width() - 14, yy))
        yy += 22

    # Правая панель: подсказки
    tips = [
        "WASD  движение",
        "SPACE  рывок (несокрушимый)",
        "ESC  меню / выход",
    ]
    tip_w = 270
    tip_x = screen_w - tip_w - 24
    tip_y = 24
    tip_h = 16 + len(tips) * 22
    tip_panel = pygame.Rect(tip_x, tip_y, tip_w, tip_h)
    draw_panel(screen, tip_panel, fill=(8, 10, 20, 180), border=(70, 100, 160))
    yy = tip_y + 10
    for tip in tips:
        text = fonts["ui_small"].render(tip, True, (200, 210, 230))
        screen.blit(text, (tip_x + 14, yy))
        yy += 22


def draw_death_screen(screen, fonts, screen_w, screen_h, boss, collector, selected_diff):
    # Затемнение
    overlay = pygame.Surface((screen_w, screen_h), pygame.SRCALPHA)
    overlay.fill((0, 0, 0, 130))
    screen.blit(overlay, (0, 0))

    # Заголовок
    title = fonts["death"].render("YOU DIED", True, (210, 30, 40))
    title_glow = fonts["death"].render("YOU DIED", True, (90, 0, 0))
    cx = screen_w // 2
    cy = screen_h // 2 - 80
    # обводка glow
    for dx, dy in [(-3, 0), (3, 0), (0, -3), (0, 3)]:
        screen.blit(title_glow, (cx - title.get_width() // 2 + dx,
                                 cy - title.get_height() // 2 + dy))
    screen.blit(title, (cx - title.get_width() // 2, cy - title.get_height() // 2))

    # Карточка статистики (расширенная — больше метрик)
    card_w, card_h = 540, 360
    card = pygame.Rect(cx - card_w // 2, cy + 80, card_w, card_h)
    draw_panel(screen, card, fill=(12, 14, 24, 220), border=(150, 60, 60),
               radius=14, border_w=3)

    sub = fonts["subtitle"].render("BATTLE  REPORT", True, (220, 200, 200))
    screen.blit(sub, (card.centerx - sub.get_width() // 2, card.y + 14))

    stats = collector.get_statistics()
    combat_rate = (boss.combos_won / boss.combos_initiated * 100) \
        if boss.combos_initiated > 0 else 0
    total_heals = stats.get('Heals_Picked', 0) + stats.get('Heals_Denied', 0)
    rows = [
        ("MODE", selected_diff),
        ("AI ACCURACY (per-attack)", f"{stats.get('Accuracy_Percent', 0)}%"),
        ("AI ACCURACY (per-frame)",  f"{stats.get('Accuracy_Frame_Pct', 0)}%"),
        ("COMBAT RATE", f"{combat_rate:.1f}%"),
        ("CLEAN ENTROPY", f"{stats.get('Clean_Entropy', 0)}"),
        ("PANIC DASHES", f"{stats.get('Panic_Dashes', 0)}"),
        ("DASH EFFICIENCY",
         f"{stats.get('Dash_Efficiency_Pct', 0)}%  "
         f"({stats.get('Dashes_Used', 0)} used)"),
        ("HEALS PICKED", f"{stats.get('Heals_Picked', 0)} / {total_heals}"),
        ("DAMAGE TAKEN", f"{stats.get('Damage_Taken', 0)}"),
    ]
    yy = card.y + 56
    for label, value in rows:
        l = fonts["ui_small"].render(label, True, (170, 170, 200))
        v = fonts["ui_small"].render(value, True, (240, 240, 240))
        screen.blit(l, (card.x + 26, yy))
        screen.blit(v, (card.right - v.get_width() - 26, yy))
        yy += 26

    hint = fonts["subtitle"].render("Press ESC to return to menu", True,
                                    (180, 180, 200))
    screen.blit(hint, (cx - hint.get_width() // 2, card.bottom + 22))


# =====================================================================
# ФОРМА АНКЕТЫ (показывается при первом запуске)
# =====================================================================
def show_profile_form(screen, fonts, bg_grad, starfield, vignette,
                      existing_profile=None):
    """Экран первичного заполнения профиля.

    Возвращает заполненный PlayerProfile или None если игрок закрыл окно.
    Управление:
      • Tab / Shift+Tab — переключение между полями
      • стрелки ← → — переключение значения для select-полей (пол, опыт)
      • Enter / клик по «НАЧАТЬ» — отправить (если валидно)
      • Esc — закрыть игру
    """
    sw, sh = screen.get_size()
    cx, cy = sw // 2, sh // 2

    # ----- состояния полей -----
    nickname = (existing_profile.nickname if existing_profile else "")
    age_text = (str(existing_profile.data.get("age", "")) if existing_profile else "")
    if age_text == "0":
        age_text = ""
    gender_options = ["не указан", "мужской", "женский", "другой"]
    gender_idx = 0
    if existing_profile:
        try:
            gender_idx = gender_options.index(existing_profile.data.get("gender", "не указан"))
        except ValueError:
            gender_idx = 0
    exp_options = ["редко (<2 ч/нед)", "средне (2–10 ч/нед)", "много (>10 ч/нед)"]
    exp_idx = 1
    if existing_profile:
        try:
            exp_idx = exp_options.index(existing_profile.data.get("game_experience", exp_options[1]))
        except ValueError:
            exp_idx = 1
    consent = bool(existing_profile.data.get("consent")) if existing_profile else False

    # Поля: 0=ник, 1=возраст, 2=пол, 3=опыт, 4=consent, 5=кнопка
    focus = 0
    fields_count = 6

    # Геометрия формы
    form_w = 600
    form_h = 580
    form_rect = pygame.Rect(cx - form_w // 2, cy - form_h // 2, form_w, form_h)

    clock = pygame.time.Clock()
    pulse_t = 0
    error_msg = ""
    error_timer = 0

    def field_rect(index):
        # 4 поля + чекбокс + кнопка. Y-координаты подобраны вручную.
        ys = [
            form_rect.y + 110,  # ник
            form_rect.y + 180,  # возраст
            form_rect.y + 250,  # пол
            form_rect.y + 320,  # опыт
            form_rect.y + 395,  # consent
            form_rect.y + 480,  # кнопка
        ]
        if index == 5:
            return pygame.Rect(form_rect.x + 80, ys[5], form_w - 160, 56)
        if index == 4:
            return pygame.Rect(form_rect.x + 30, ys[4], form_w - 60, 50)
        return pygame.Rect(form_rect.x + 30, ys[index], form_w - 60, 48)

    while True:
        pulse_t += 1
        starfield.update()
        if error_timer > 0:
            error_timer -= 1
        else:
            error_msg = ""

        # ----- ввод -----
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return None
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    return None
                if event.key == pygame.K_TAB:
                    direction = -1 if (pygame.key.get_mods() & pygame.KMOD_SHIFT) else 1
                    focus = (focus + direction) % fields_count
                elif event.key in (pygame.K_DOWN, pygame.K_UP):
                    focus = (focus + (1 if event.key == pygame.K_DOWN else -1)) % fields_count
                elif event.key == pygame.K_RETURN:
                    if focus == 4:
                        consent = not consent
                    else:
                        # «отправить» только если на кнопке или на любом поле,
                        # но валидация обязательная
                        ok, err = _validate_form(nickname, age_text, consent)
                        if ok:
                            prof = PlayerProfile()
                            prof.initialize_new(
                                nickname=nickname.strip(),
                                age=int(age_text) if age_text else 0,
                                gender=gender_options[gender_idx],
                                experience=exp_options[exp_idx],
                                consent=consent
                            )
                            prof.save()
                            return prof
                        else:
                            error_msg = err
                            error_timer = 180
                elif event.key == pygame.K_SPACE and focus == 4:
                    consent = not consent
                elif event.key in (pygame.K_LEFT, pygame.K_RIGHT):
                    delta = -1 if event.key == pygame.K_LEFT else 1
                    if focus == 2:
                        gender_idx = (gender_idx + delta) % len(gender_options)
                    elif focus == 3:
                        exp_idx = (exp_idx + delta) % len(exp_options)
                elif focus == 0:
                    if event.key == pygame.K_BACKSPACE:
                        nickname = nickname[:-1]
                    elif event.unicode and event.unicode.isprintable() and len(nickname) < 24:
                        nickname += event.unicode
                elif focus == 1:
                    if event.key == pygame.K_BACKSPACE:
                        age_text = age_text[:-1]
                    elif event.unicode.isdigit() and len(age_text) < 3:
                        age_text += event.unicode

            elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                mx, my = event.pos
                # клики по полям
                for i in range(fields_count):
                    if field_rect(i).collidepoint(mx, my):
                        if i == 4:
                            consent = not consent
                        elif i == 5:
                            ok, err = _validate_form(nickname, age_text, consent)
                            if ok:
                                prof = PlayerProfile()
                                prof.initialize_new(
                                    nickname=nickname.strip(),
                                    age=int(age_text) if age_text else 0,
                                    gender=gender_options[gender_idx],
                                    experience=exp_options[exp_idx],
                                    consent=consent
                                )
                                prof.save()
                                return prof
                            else:
                                error_msg = err
                                error_timer = 180
                        else:
                            focus = i
                        break

        # ----- рендер -----
        screen.blit(bg_grad, (0, 0))
        starfield.draw(screen)

        # Заголовок (используем шрифт menu вместо title — он компактнее)
        title = fonts["menu"].render("PROFILE", True, (220, 240, 255))
        screen.blit(title, (cx - title.get_width() // 2, form_rect.y - 90))
        sub = fonts["subtitle"].render(
            "Анкета для научного исследования",
            True, (160, 190, 230)
        )
        screen.blit(sub, (cx - sub.get_width() // 2, form_rect.y - 50))

        # Панель
        draw_panel(screen, form_rect, fill=(12, 14, 22, 220),
                   border=(80, 130, 200), radius=14, border_w=2)

        # Поля
        _draw_text_field(screen, fonts, field_rect(0), "Никнейм",
                         nickname, focus == 0, max_len=24)
        _draw_text_field(screen, fonts, field_rect(1), "Возраст",
                         age_text, focus == 1, max_len=3, hint="0-120")
        _draw_select_field(screen, fonts, field_rect(2), "Пол",
                           gender_options, gender_idx, focus == 2, pulse_t)
        _draw_select_field(screen, fonts, field_rect(3), "Игровой опыт",
                           exp_options, exp_idx, focus == 3, pulse_t)
        _draw_consent_field(screen, fonts, field_rect(4), consent, focus == 4)
        _draw_submit_button(screen, fonts, field_rect(5), focus == 5, pulse_t)

        # Подсказка управления
        hint_y = form_rect.bottom + 20
        hint_text = "TAB/↑↓ — поле   ←→ — значение   ENTER — далее   ESC — выход"
        hint = fonts["ui_small"].render(hint_text, True, (140, 170, 210))
        screen.blit(hint, (cx - hint.get_width() // 2, hint_y))

        # Ошибка валидации
        if error_msg:
            err = fonts["ui"].render(error_msg, True, (240, 110, 110))
            screen.blit(err, (cx - err.get_width() // 2, hint_y + 26))

        screen.blit(vignette, (0, 0))
        pygame.display.flip()
        clock.tick(FPS)


def _validate_form(nickname, age_text, consent):
    if len(nickname.strip()) < 2:
        return False, "Никнейм должен содержать минимум 2 символа"
    if not age_text:
        return False, "Укажите ваш возраст"
    try:
        age = int(age_text)
        if age < 5 or age > 120:
            return False, "Возраст должен быть от 5 до 120"
    except ValueError:
        return False, "Возраст — только цифры"
    if not consent:
        return False, "Необходимо согласие на использование данных"
    return True, ""


def _draw_text_field(screen, fonts, rect, label, value, focused,
                     max_len=24, hint=""):
    label_surf = fonts["ui_small"].render(label, True, (150, 180, 220))
    screen.blit(label_surf, (rect.x + 4, rect.y - 18))

    border_col = (140, 200, 255) if focused else (60, 90, 140)
    pygame.draw.rect(screen, (8, 12, 22), rect, border_radius=6)
    pygame.draw.rect(screen, border_col, rect, 2, border_radius=6)

    text_col = (230, 235, 245) if value else (110, 130, 160)
    display_text = value if value else (hint or "")
    text_surf = fonts["ui"].render(display_text, True, text_col)
    screen.blit(text_surf, (rect.x + 12, rect.y + rect.height // 2 - text_surf.get_height() // 2))

    # Курсор
    if focused and (pygame.time.get_ticks() // 400) % 2 == 0:
        cur_x = rect.x + 12 + (text_surf.get_width() if value else 0)
        cur_y1 = rect.y + 8
        cur_y2 = rect.y + rect.height - 8
        pygame.draw.line(screen, (220, 240, 255), (cur_x, cur_y1), (cur_x, cur_y2), 2)


def _draw_select_field(screen, fonts, rect, label, options, idx, focused, pulse_t):
    label_surf = fonts["ui_small"].render(label, True, (150, 180, 220))
    screen.blit(label_surf, (rect.x + 4, rect.y - 18))

    border_col = (140, 200, 255) if focused else (60, 90, 140)
    pygame.draw.rect(screen, (8, 12, 22), rect, border_radius=6)
    pygame.draw.rect(screen, border_col, rect, 2, border_radius=6)

    # Стрелки слева/справа
    arrow_col = (200, 220, 245) if focused else (100, 130, 170)
    pulse = 0.5 + 0.5 * math.sin(pulse_t * 0.15) if focused else 0.5
    ax = int(8 * pulse)
    pygame.draw.polygon(screen, arrow_col, [
        (rect.x + 14 - ax, rect.centery),
        (rect.x + 24 - ax, rect.centery - 8),
        (rect.x + 24 - ax, rect.centery + 8),
    ])
    pygame.draw.polygon(screen, arrow_col, [
        (rect.right - 14 + ax, rect.centery),
        (rect.right - 24 + ax, rect.centery - 8),
        (rect.right - 24 + ax, rect.centery + 8),
    ])

    text_surf = fonts["ui"].render(options[idx], True, (230, 235, 245))
    screen.blit(text_surf, (rect.centerx - text_surf.get_width() // 2,
                            rect.centery - text_surf.get_height() // 2))


def _draw_consent_field(screen, fonts, rect, checked, focused):
    border_col = (140, 200, 255) if focused else (60, 90, 140)
    pygame.draw.rect(screen, (8, 12, 22), rect, border_radius=6)
    pygame.draw.rect(screen, border_col, rect, 2, border_radius=6)

    # Чекбокс слева
    box = pygame.Rect(rect.x + 14, rect.centery - 11, 22, 22)
    pygame.draw.rect(screen, (8, 14, 24), box, border_radius=4)
    pygame.draw.rect(screen, (180, 220, 255), box, 2, border_radius=4)
    if checked:
        pygame.draw.line(screen, (130, 240, 160),
                         (box.x + 4, box.centery + 1),
                         (box.x + 9, box.bottom - 5), 3)
        pygame.draw.line(screen, (130, 240, 160),
                         (box.x + 9, box.bottom - 5),
                         (box.right - 3, box.y + 4), 3)

    text = "Согласен на использование анонимных данных в научной работе"
    surf = fonts["ui_small"].render(text, True, (210, 220, 235))
    screen.blit(surf, (box.right + 14, rect.centery - surf.get_height() // 2))


def _draw_submit_button(screen, fonts, rect, focused, pulse_t):
    pulse = 0.5 + 0.5 * math.sin(pulse_t * 0.12)
    if focused:
        col = (int(40 + 100 * pulse), int(140 + 70 * pulse), int(220 + 30 * pulse))
        border_col = (220, 240, 255)
    else:
        col = (40, 80, 130)
        border_col = (90, 130, 180)

    pygame.draw.rect(screen, col, rect, border_radius=10)
    pygame.draw.rect(screen, border_col, rect, 2, border_radius=10)

    text = fonts["menu"].render("НАЧАТЬ ИГРАТЬ", True, (240, 250, 255))
    screen.blit(text, (rect.centerx - text.get_width() // 2,
                       rect.centery - text.get_height() // 2))


def show_menu(screen, fonts, bg_grad, starfield, vignette, profile=None):
    selected = 0
    options = [("EASY", (100, 230, 130)), ("MEDIUM", (240, 220, 100)), ("HARD", (240, 90, 90))]
    pulse_t = 0
    while True:
        pulse_t += 1
        starfield.update()

        screen.blit(bg_grad, (0, 0))
        starfield.draw(screen)

        # Большой заголовок с мягким свечением
        cx = screen.get_rect().centerx
        cy = screen.get_rect().centery

        title_y = cy - 260
        title = fonts["title"].render("BOSS FIGHT", True, (240, 245, 255))
        title_shadow = fonts["title"].render("BOSS FIGHT", True, (10, 10, 30))

        # Soft glow позади заголовка — через draw_glow (правильный falloff)
        title_cx = cx
        title_cy = title_y + title.get_height() // 2
        draw_glow(screen, (title_cx, title_cy), 280, (60, 90, 180), strength=0.55)
        draw_glow(screen, (title_cx, title_cy), 160, (90, 130, 220), strength=0.45)

        # Подчёркивающая горизонтальная линия
        line_w = title.get_width() + 60
        line_y = title_y + title.get_height() + 8
        pygame.draw.line(screen, (90, 130, 200, 255),
                         (cx - line_w // 2, line_y),
                         (cx + line_w // 2, line_y), 2)

        screen.blit(title_shadow, (cx - title.get_width() // 2 + 3, title_y + 3))
        screen.blit(title, (cx - title.get_width() // 2, title_y))

        sub = fonts["subtitle"].render("DISTANCE-AWARE  AI  EXPERIMENT", True, (140, 170, 220))
        screen.blit(sub, (cx - sub.get_width() // 2, line_y + 12))

        # Меню
        menu_w = 480
        menu_h = 50 * len(options) + 30
        menu_rect = pygame.Rect(cx - menu_w // 2, cy - 50, menu_w, menu_h)
        draw_panel(screen, menu_rect, fill=(12, 14, 22, 200), border=(80, 110, 170),
                   radius=14, border_w=2)

        for i, (name, color) in enumerate(options):
            row_y = menu_rect.y + 18 + i * 50
            row_rect = pygame.Rect(menu_rect.x + 16, row_y, menu_w - 32, 40)
            if i == selected:
                pulse = 0.5 + 0.5 * math.sin(pulse_t * 0.12)
                hl = (int(40 + 60 * pulse), int(60 + 80 * pulse), int(120 + 80 * pulse))
                pygame.draw.rect(screen, hl, row_rect, border_radius=8)
                pygame.draw.rect(screen, (200, 220, 255), row_rect, 2, border_radius=8)
                # маркер
                pygame.draw.polygon(screen, (220, 240, 255),
                                    [(row_rect.x + 12, row_rect.centery - 8),
                                     (row_rect.x + 22, row_rect.centery),
                                     (row_rect.x + 12, row_rect.centery + 8)])
            num_text = fonts["menu_small"].render(f"{i + 1}", True, (160, 180, 220))
            screen.blit(num_text, (row_rect.x + 36, row_rect.centery - num_text.get_height() // 2))
            name_text = fonts["menu"].render(name, True, color)
            screen.blit(name_text, (row_rect.x + 70, row_rect.centery - name_text.get_height() // 2))
            # описание справа
            desc_map = {
                "EASY":   "4 atk · static · ~1.3/s",
                "MEDIUM": "6 atk · adaptive · ~2.4/s",
                "HARD":   "10 atk · adaptive · ~3.4/s",
            }
            desc_text = fonts["ui_small"].render(desc_map[name], True, (170, 180, 210))
            screen.blit(desc_text, (row_rect.right - desc_text.get_width() - 14,
                                    row_rect.centery - desc_text.get_height() // 2))

        # Brain статус
        brain_status = "Brain memory: clean"
        brain_color = (140, 160, 200)
        if os.path.exists(BRAIN_FILE):
            brain_status = "Brain memory: TRAINED"
            brain_color = (180, 200, 255)
        bs = fonts["subtitle"].render(brain_status, True, brain_color)
        screen.blit(bs, (cx - bs.get_width() // 2, menu_rect.bottom + 22))

        # Подсказки
        hint = fonts["ui_small"].render(
            "↑/↓ — выбор   ENTER — старт   1/2/3 — быстрый выбор   ESC — выход",
            True, (140, 160, 200))
        screen.blit(hint, (cx - hint.get_width() // 2, menu_rect.bottom + 60))

        # Плашка с профилем (внизу) + кнопка «сменить»
        switch_rect = None
        if profile is not None and profile.is_valid:
            label = (f"Профиль: {profile.nickname}  ·  "
                     f"игр сыграно: {profile.data.get('session_count', 0)}")
            ps = fonts["ui_small"].render(label, True, (160, 180, 210))
            ps_y = screen.get_rect().bottom - 40
            screen.blit(ps, (cx - ps.get_width() // 2 - 80, ps_y))

            switch_text = fonts["ui_small"].render("[Сменить]", True, (200, 230, 255))
            switch_rect = pygame.Rect(0, 0, switch_text.get_width() + 16,
                                      switch_text.get_height() + 8)
            switch_rect.midleft = (cx + ps.get_width() // 2 - 70, ps_y + ps.get_height() // 2)
            pygame.draw.rect(screen, (40, 70, 110), switch_rect, border_radius=4)
            pygame.draw.rect(screen, (110, 160, 220), switch_rect, 1, border_radius=4)
            screen.blit(switch_text, (switch_rect.x + 8, switch_rect.y + 4))

        screen.blit(vignette, (0, 0))

        pygame.display.flip()

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return None
            if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                if switch_rect is not None and switch_rect.collidepoint(event.pos):
                    return "__SWITCH_PROFILE__"
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    return None
                if event.key == pygame.K_1:
                    return "EASY"
                if event.key == pygame.K_2:
                    return "MEDIUM"
                if event.key == pygame.K_3:
                    return "HARD"
                if event.key in (pygame.K_DOWN, pygame.K_s):
                    selected = (selected + 1) % len(options)
                if event.key in (pygame.K_UP, pygame.K_w):
                    selected = (selected - 1) % len(options)
                if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                    return options[selected][0]


def _render_spaced_text(font, text, color, tracking=10,
                        shadow_color=None, shadow_offset=(0, 0),
                        outline_color=None, outline_thickness=0):
    """Рендерит строку буква за буквой с заданным интервалом (tracking, px).

    У плотных шрифтов вроде Impact в больших размерах глифы почти соприкасаются —
    стандартный font.render() выдаёт нечитаемое месиво. Эта функция расставляет
    каждую букву отдельно. Опционально рисует тень или обводку для читаемости
    поверх ярких эффектов.
    """
    if not text:
        return font.render(" ", True, color)
    glyphs = [font.render(ch, True, color) for ch in text]
    height = max(g.get_height() for g in glyphs)
    width = sum(g.get_width() for g in glyphs) + tracking * (len(glyphs) - 1)

    # Запас по краям — чтобы тень/обводка не обрезались
    pad_l = max(outline_thickness, max(0, -shadow_offset[0]))
    pad_r = max(outline_thickness, max(0, shadow_offset[0]))
    pad_t = max(outline_thickness, max(0, -shadow_offset[1]))
    pad_b = max(outline_thickness, max(0, shadow_offset[1]))

    surf = pygame.Surface(
        (max(1, width + pad_l + pad_r), height + pad_t + pad_b),
        pygame.SRCALPHA
    )

    x = pad_l
    for i, g in enumerate(glyphs):
        ch = text[i]
        # Обводка: рисуем тёмную копию глифа со смещениями по 8 направлениям
        if outline_color is not None and outline_thickness > 0:
            o = font.render(ch, True, outline_color)
            for dx in (-outline_thickness, 0, outline_thickness):
                for dy in (-outline_thickness, 0, outline_thickness):
                    if dx == 0 and dy == 0:
                        continue
                    surf.blit(o, (x + dx, pad_t + dy))
        # Тень
        if shadow_color is not None:
            sh = font.render(ch, True, shadow_color)
            surf.blit(sh, (x + shadow_offset[0], pad_t + shadow_offset[1]))
        # Сам глиф
        surf.blit(g, (x, pad_t))
        x += g.get_width() + tracking
    return surf


def show_victory_dialog(screen, fonts, vignette, milestone_min, snapshot,
                        player, boss, collector, selected_diff):
    """Пауза-меню при достижении временного рубежа.

    Возвращает 'continue' (продолжить со щитом) или 'finish' (завершить,
    сохранить и в главное меню).
    """
    selected = 0
    options = [
        ("CONTINUE", "1 секунда щита и продолжить", (130, 230, 255)),
        ("FINISH",   "сохранить результат и в меню", (240, 200, 130)),
    ]

    clock = pygame.time.Clock()
    pulse_t = 0
    intro = 18  # короткая анимация выезжания (в кадрах)
    while True:
        pulse_t += 1
        intro_t = clamp(pulse_t / intro, 0.0, 1.0)
        ease = intro_t * intro_t * (3 - 2 * intro_t)  # smoothstep

        # Замороженный кадр игры
        screen.blit(snapshot, (0, 0))
        # Затемняющий слой (постепенно появляется)
        ov = pygame.Surface(screen.get_size(), pygame.SRCALPHA)
        ov.fill((6, 8, 18, int(170 * ease)))
        screen.blit(ov, (0, 0))

        cx = screen.get_rect().centerx
        cy = screen.get_rect().centery

        # Заголовок "SURVIVED M:00"
        title_text = f"SURVIVED  {milestone_min}:00"
        title = fonts["title"].render(title_text, True, (210, 235, 255))
        title_shadow = fonts["title"].render(title_text, True, (10, 20, 40))
        title_y = cy - 240 - int(40 * (1 - ease))

        # Свечение позади заголовка
        title_cx = cx
        title_cy = title_y + title.get_height() // 2
        draw_glow(screen, (title_cx, title_cy), 300, (60, 130, 200),
                  strength=0.55 * ease)
        draw_glow(screen, (title_cx, title_cy), 170, (90, 160, 220),
                  strength=0.45 * ease)

        # Подчёркивание
        line_w = title.get_width() + 60
        line_y = title_y + title.get_height() + 8
        pygame.draw.line(screen, (110, 170, 230),
                         (cx - line_w // 2, line_y),
                         (cx + line_w // 2, line_y), 2)

        screen.blit(title_shadow, (cx - title.get_width() // 2 + 3, title_y + 3))
        screen.blit(title, (cx - title.get_width() // 2, title_y))

        sub = fonts["subtitle"].render("Продолжить или закончить бой?", True, (170, 200, 240))
        screen.blit(sub, (cx - sub.get_width() // 2, line_y + 14))

        # Карточка со статистикой
        stats = collector.get_statistics()
        combat_rate = (boss.combos_won / boss.combos_initiated * 100) \
            if boss.combos_initiated > 0 else 0
        total_heals = (stats.get('Heals_Picked', 0)
                       + stats.get('Heals_Denied', 0))
        stat_lines = [
            ("HP", f"{int(player.hp_display)} / 100"),
            ("AI ACCURACY (attack)", f"{stats.get('Accuracy_Percent', 0)}%"),
            ("AI ACCURACY (frame)",  f"{stats.get('Accuracy_Frame_Pct', 0)}%"),
            ("COMBAT RATE", f"{combat_rate:.1f}%"),
            ("DASH EFFICIENCY", f"{stats.get('Dash_Efficiency_Pct', 0)}%"),
            ("HEALS", f"{stats.get('Heals_Picked', 0)} / {total_heals}"),
            ("DAMAGE TAKEN", f"{stats.get('Damage_Taken', 0)}"),
        ]
        card_w = 480
        card_h = 24 + 24 * len(stat_lines) + 16
        card = pygame.Rect(cx - card_w // 2, cy - 90, card_w, card_h)
        draw_panel(screen, card, fill=(12, 14, 22, 220), border=(80, 130, 200),
                   radius=12, border_w=2)
        yy = card.y + 16
        cap = fonts["ui"].render("BATTLE  REPORT", True, (200, 220, 240))
        screen.blit(cap, (card.centerx - cap.get_width() // 2, yy))
        yy += 30
        for label, value in stat_lines:
            l = fonts["ui_small"].render(label, True, (150, 180, 220))
            v = fonts["ui_small"].render(value, True, (230, 235, 245))
            screen.blit(l, (card.x + 22, yy))
            screen.blit(v, (card.right - v.get_width() - 22, yy))
            yy += 22

        # Меню вариантов
        menu_w = 600
        menu_h = 65 * len(options) + 30
        menu_rect = pygame.Rect(cx - menu_w // 2, card.bottom + 24, menu_w, menu_h)
        draw_panel(screen, menu_rect, fill=(12, 14, 22, 220), border=(80, 130, 200),
                   radius=14, border_w=2)
        for i, (key, desc, color) in enumerate(options):
            row_y = menu_rect.y + 18 + i * 65
            row_rect = pygame.Rect(menu_rect.x + 16, row_y, menu_w - 32, 54)
            if i == selected:
                pulse = 0.5 + 0.5 * math.sin(pulse_t * 0.12)
                hl = (int(40 + 60 * pulse), int(70 + 80 * pulse), int(120 + 80 * pulse))
                pygame.draw.rect(screen, hl, row_rect, border_radius=8)
                pygame.draw.rect(screen, (200, 220, 255), row_rect, 2, border_radius=8)
                pygame.draw.polygon(screen, (220, 240, 255),
                                    [(row_rect.x + 12, row_rect.centery - 8),
                                     (row_rect.x + 22, row_rect.centery),
                                     (row_rect.x + 12, row_rect.centery + 8)])
            name = fonts["menu"].render(key, True, color)
            screen.blit(name, (row_rect.x + 50,
                               row_rect.centery - name.get_height() // 2 - 8))
            d = fonts["ui_small"].render(desc, True, (170, 200, 230))
            screen.blit(d, (row_rect.x + 50, row_rect.centery + 8))

        hint = fonts["ui_small"].render(
            "↑/↓ — выбор · ENTER — подтвердить · ESC — закончить",
            True, (140, 160, 200))
        screen.blit(hint, (cx - hint.get_width() // 2, menu_rect.bottom + 22))

        screen.blit(vignette, (0, 0))
        pygame.display.flip()

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return "finish"
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    return "finish"
                if event.key in (pygame.K_DOWN, pygame.K_s):
                    selected = (selected + 1) % len(options)
                if event.key in (pygame.K_UP, pygame.K_w):
                    selected = (selected - 1) % len(options)
                if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                    return options[selected][0].lower()
        clock.tick(FPS)


def show_countdown(screen, fonts, bg_grad, starfield, vignette):
    clock = pygame.time.Clock()
    for value in (3, 2, 1, "FIGHT!"):
        frames = 50
        for f in range(frames):
            t = f / frames
            scale = 1.0 + 0.5 * (1 - t) ** 2
            alpha = clamp(int(255 * (1 - (t * 1.4 - 0.4))), 30, 255)

            starfield.update()
            screen.blit(bg_grad, (0, 0))
            starfield.draw(screen)

            label = str(value)
            color = (255, 80, 80) if value == "FIGHT!" else (240, 240, 250)
            base_font = fonts["countdown"]
            # Цифры — без интервала; "FIGHT!" — с расширенным трекингом и тёмной
            # обводкой, чтобы буквы читались поверх свечения.
            if value == "FIGHT!":
                text = _render_spaced_text(
                    base_font, label, color,
                    tracking=22,
                    outline_color=(40, 0, 0),
                    outline_thickness=4,
                )
            else:
                text = _render_spaced_text(
                    base_font, label, color,
                    tracking=0,
                    outline_color=(15, 15, 25),
                    outline_thickness=3,
                )
            sw = int(text.get_width() * scale)
            sh = int(text.get_height() * scale)
            text_scaled = pygame.transform.smoothscale(text, (max(1, sw), max(1, sh)))
            text_scaled.set_alpha(alpha)
            cx = screen.get_rect().centerx
            cy = screen.get_rect().centery
            # glow за текстом
            draw_glow(screen, (cx, cy), 240, color)
            screen.blit(text_scaled, (cx - text_scaled.get_width() // 2,
                                      cy - text_scaled.get_height() // 2))

            screen.blit(vignette, (0, 0))
            pygame.display.flip()
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return
            clock.tick(FPS)


# =====================================================================
# MAIN
# =====================================================================
def main():
    pygame.init()
    pygame.display.set_caption("BOSS FIGHT")
    flags = pygame.FULLSCREEN | pygame.SCALED
    screen = pygame.display.set_mode((LOGICAL_WIDTH, LOGICAL_HEIGHT), flags)

    screen_w, screen_h = LOGICAL_WIDTH, LOGICAL_HEIGHT

    clock = pygame.time.Clock()
    fonts = {
        "ui": pygame.font.SysFont("Consolas", 18, bold=True),
        "ui_small": pygame.font.SysFont("Consolas", 14),
        "title": pygame.font.SysFont("Times New Roman", 96, bold=True),
        "subtitle": pygame.font.SysFont("Consolas", 22),
        "menu": pygame.font.SysFont("Consolas", 32, bold=True),
        "menu_small": pygame.font.SysFont("Consolas", 18),
        "death": pygame.font.SysFont("Times New Roman", 130, bold=True),
        # Impact уже сам по себе очень жирный — синтетический bold ломает
        # тонкие штрихи (например, перекладину буквы H).
        "countdown": pygame.font.SysFont("Impact", 220, bold=False),
    }

    # Пред-генерация фонов (один раз)
    bg_grad = make_bg_gradient(screen_w, screen_h, BG_TOP, BG_BOTTOM)
    vignette = make_vignette(screen_w, screen_h)
    starfield = StarField(screen_w, screen_h, 180)

    # Канвас всего мира — на него рисуем игру; потом блитим в screen с тряской
    game_canvas = pygame.Surface((screen_w, screen_h))

    # ---- Загрузка/первичное заполнение профиля ----
    profile = PlayerProfile.load()
    if not profile.is_valid:
        # Анкета. Если игрок закрыл окно — выходим из игры.
        new_profile = show_profile_form(screen, fonts, bg_grad, starfield, vignette)
        if new_profile is None:
            pygame.quit()
            return
        profile = new_profile

    app_running = True
    while app_running:
        try:
            selected_diff = show_menu(screen, fonts, bg_grad, starfield, vignette,
                                       profile=profile)
            # Особое значение от меню — игрок попросил сменить профиль
            if selected_diff == "__SWITCH_PROFILE__":
                PlayerProfile.delete_file()
                new_profile = show_profile_form(screen, fonts, bg_grad,
                                                starfield, vignette)
                if new_profile is None:
                    app_running = False
                    break
                profile = new_profile
                continue
            if not selected_diff:
                app_running = False
                break

            show_countdown(screen, fonts, bg_grad, starfield, vignette)
            # Арена опущена ниже центра, чтобы верхний HUD-блок всегда был над ней.
            arena_top = min((screen_h - ARENA_HEIGHT) - 10, (screen_h - ARENA_HEIGHT) // 2 + 36)
            arena_rect = pygame.Rect((screen_w - ARENA_WIDTH) // 2,
                                     max(0, arena_top),
                                     ARENA_WIDTH, ARENA_HEIGHT)
            arena_floor = make_arena_floor(arena_rect)
            pygame.display.set_caption(f"BOSS FIGHT — {selected_diff}")

            collector = ResearchDataCollector()
            difficulty_config = DIFFICULTY_SETTINGS[selected_diff]
            player = Player(arena_rect, difficulty_config)
            boss = Boss(arena_rect, selected_diff, collector)
            FX.reset()

            game_running = True
            start_time = pygame.time.get_ticks()
            frame = 0
            # Накопленное "паузное" время — не учитывается в игровой длительности
            pause_offset_ms = 0
            milestone_interval_sec = 180.0  # 3 минуты выживания
            next_milestone_sec = milestone_interval_sec
            survived_count = 0
            # Аптечки: появляются раз в минуту и живут 10 секунд.
            heal_items = []
            heal_interval_sec = 60.0
            next_heal_spawn_sec = heal_interval_sec
            heal_lifetime_frames = 600  # 10 сек * 60 fps

            while game_running:
                frame += 1

                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        app_running = False
                        game_running = False
                    elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                        if player.dead or (pygame.time.get_ticks() - start_time - pause_offset_ms > 5000):
                            save_game_data(player, boss, start_time + pause_offset_ms,
                                           selected_diff, collector,
                                           screen=screen, fonts=fonts,
                                           profile=profile)
                        game_running = False

                keys = pygame.key.get_pressed()
                if not player.dead:
                    hp_before = player.hp
                    move = player.update(keys)
                    player.move_history.append(move)

                    is_forced = check_is_move_forced(player, boss)
                    is_threat_active = check_is_combat_active(boss)

                    boss.brain.record_player_reaction(
                        move,
                        player.is_dashing,
                        player.dash_started_this_frame,
                        collector,
                        is_forced,
                        player.took_damage_this_frame,
                        is_threat_active
                    )

                    boss.update(player, heal_items)

                    # Учёт полученного урона (по дельте HP).
                    # Хилка не считается, т.к. там HP растёт (delta < 0).
                    delta = hp_before - player.hp
                    if delta > 0 and not collector.metrics_paused:
                        collector.record_damage_taken(delta)

                # === Аптечки: спавн и обновление ===
                # Текущее игровое время (без учёта пауз)
                game_t_sec = (pygame.time.get_ticks() - start_time - pause_offset_ms) / 1000

                # Спавн новой аптечки
                if (not player.dead
                        and game_t_sec >= next_heal_spawn_sec
                        and not any(not h.done for h in heal_items)):
                    # Несколько попыток выбрать точку, удалённую и от боса,
                    # и от стен арены.
                    spawn_x, spawn_y = arena_rect.centerx, arena_rect.centery
                    for _ in range(20):
                        cand_x = random.uniform(arena_rect.left + 80,
                                                arena_rect.right - 80)
                        cand_y = random.uniform(arena_rect.top + 80,
                                                arena_rect.bottom - 80)
                        d_boss = math.hypot(cand_x - boss.rect.centerx,
                                            cand_y - boss.rect.centery)
                        d_player = math.hypot(cand_x - player.rect.centerx,
                                              cand_y - player.rect.centery)
                        # Не у самого игрока — иначе подберёт мгновенно.
                        # И не вплотную к боссу.
                        if d_boss > 220 and d_player > 120:
                            spawn_x, spawn_y = cand_x, cand_y
                            break
                    heal_items.append(HealItem(spawn_x, spawn_y,
                                               lifetime=heal_lifetime_frames))
                    # Сигнал появления — частицы и едва заметная вспышка.
                    FX.particles.burst(spawn_x, spawn_y, count=22,
                                       color=(140, 240, 160), speed=4,
                                       life=30, size=4)
                    FX.add_floating(spawn_x, spawn_y - 30,
                                    "+HP", (160, 255, 180))
                    next_heal_spawn_sec += heal_interval_sec

                # Обновим аптечки и подсчитаем метрики до удаления.
                for h in heal_items[:]:
                    was_collected = h.collected
                    was_expired = h.expired
                    if not player.dead:
                        h.update(player)
                    if h.collected and not was_collected:
                        collector.heals_picked += 1
                    if h.expired and not was_expired:
                        collector.heals_expired += 1
                        # Если игрок был близко (но не успел) — отдельная метрика.
                        d_to_player = math.hypot(h.x - player.rect.centerx,
                                                 h.y - player.rect.centery)
                        if d_to_player < 140:
                            collector.heals_denied_close += 1
                    if h.done:
                        heal_items.remove(h)

                # Авто-вернуть цвет (наследие исходной логики, для совместимости)
                if player.took_damage_this_frame and not player.dead:
                    player.color = HIT_COL
                elif not player.is_dashing:
                    player.color = PLAYER_COL

                # Эмбиент-частицы в арене
                if frame % 5 == 0:
                    px = random.uniform(arena_rect.left + 8, arena_rect.right - 8)
                    py = random.uniform(arena_rect.top + 8, arena_rect.bottom - 8)
                    FX.particles.list.append(Particle(
                        px, py,
                        random.uniform(-0.2, 0.2), random.uniform(-0.5, -0.05),
                        life=random.randint(60, 110), size=random.uniform(1.2, 2.4),
                        color=(80, 110, 180), glow=False, drag=0.99
                    ))

                # FX update
                FX.update()
                starfield.update()

                # ---------- РЕНДЕР ----------
                # 1) Фон (на канвас)
                game_canvas.blit(bg_grad, (0, 0))
                starfield.draw(game_canvas)

                # 2) Арена
                draw_arena(game_canvas, arena_rect, arena_floor, frame)

                # 2.5) Аптечки на полу (под бассом и игроком)
                for h in heal_items:
                    h.draw(game_canvas, frame)

                # 3) Боcc, его атаки и игрок
                boss.draw(game_canvas, frame)
                if not player.dead:
                    player.draw(game_canvas, frame)

                # 4) Частицы поверх (additive)
                FX.particles.draw(game_canvas)

                # 5) Виньетка
                game_canvas.blit(vignette, (0, 0))

                # 6) Блит на экран с тряской
                ox, oy = FX.shake.offset()
                screen.fill((0, 0, 0))
                screen.blit(game_canvas, (ox, oy))

                # 7) HUD (без тряски)
                elapsed_game_sec_for_hud = (
                    pygame.time.get_ticks() - start_time - pause_offset_ms
                ) / 1000
                draw_hud(screen, fonts, player, boss, collector, selected_diff,
                         screen_w, screen_h,
                         elapsed_sec=elapsed_game_sec_for_hud,
                         next_milestone_sec=next_milestone_sec)

                # 8) Floating-text (числа урона)
                for ft in FX.floating:
                    font = fonts["ui"]
                    surf = font.render(ft.text, True, ft.color)
                    surf.set_alpha(int(255 * (ft.life / ft.life_max)))
                    screen.blit(surf, (int(ft.x) - surf.get_width() // 2, int(ft.y)))

                # 9) Death screen
                if player.dead:
                    draw_death_screen(screen, fonts, screen_w, screen_h, boss,
                                      collector, selected_diff)

                # 10) Flash (поверх всего)
                FX.flash.draw(screen)

                pygame.display.flip()
                clock.tick(FPS)
                # Экран смерти: не копим игровые секунды и длительность сессии
                # (save_game_data) пока игрок читает надпись и жмёт ESC.
                if player.dead:
                    pause_offset_ms += clock.get_time()

                # === Проверка временного рубежа выживания ===
                if not player.dead:
                    elapsed_game_sec = (pygame.time.get_ticks() - start_time - pause_offset_ms) / 1000
                    if elapsed_game_sec >= next_milestone_sec:
                        survived_count += 1
                        # С этого момента — «меню» рубежа; не игровое время.
                        pause_start = pygame.time.get_ticks()
                        snapshot = screen.copy()
                        # Лёгкая вспышка при достижении рубежа
                        FX.flash.trigger(70, (140, 200, 255))
                        choice = show_victory_dialog(
                            screen, fonts, vignette,
                            milestone_min=int(next_milestone_sec // 60),
                            snapshot=snapshot,
                            player=player, boss=boss,
                            collector=collector, selected_diff=selected_diff
                        )
                        # Учитываем время, проведённое в диалоге, чтобы оно
                        # не считалось игровым временем
                        pause_offset_ms += pygame.time.get_ticks() - pause_start
                        if choice == "finish":
                            save_game_data(player, boss, start_time + pause_offset_ms,
                                           selected_diff, collector,
                                           screen=screen, fonts=fonts,
                                           profile=profile)
                            game_running = False
                        else:
                            # 1 секунда щита (60 кадров)
                            player.grant_invuln(60)
                            next_milestone_sec += milestone_interval_sec
                            # Сбросим shake/flash, чтобы возврат был мягким
                            FX.shake.intensity = 0
                            FX.shake.timer = 0
                            # Сбрасываем wall-clock-таймеры боса/коллектора,
                            # чтобы диалог не считался "временем простоя"
                            now = time.time()
                            boss.last_state_change_time = now
                            boss.panic_counter_deque.clear()
                            collector.attack_start_time = 0
                            boss.brain.finalize_prediction(collector)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"CRITICAL ERROR: {e}")

    pygame.quit()


if __name__ == "__main__":
    main()
