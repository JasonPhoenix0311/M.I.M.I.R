"""Menú de arranque de Mimir (consola), al encender el PC.

Devuelve la elección como código de salida: 1 trabajo · 2 concentración · 3 hibernación · 4 apagado.
Si no eliges nada en TIMEOUT segundos, entra en segundo plano (1).
"""

import msvcrt
import os
import sys
import time

TIMEOUT = 60
C = "\033[38;2;53;208;255m"     # cian
G = "\033[38;2;255;181;71m"     # dorado
M = "\033[38;2;123;151;179m"    # gris azulado
B = "\033[1m"
R = "\033[0m"

BANNER = rf"""
{C}   __  __   ___   __  __   ___   ____
  |  \/  | |_ _| |  \/  | |_ _| |  _ \
  | |\/| |  | |  | |\/| |  | |  | |_) |
  | |  | |  | |  | |  | |  | |  |  _ <
  |_|  |_| |___| |_|  |_| |___| |_| \_\ {R}
{M}      guardián de la sabiduría · asistente de {{user}}{R}
"""

OPTIONS = [
    ("1", "Segundo plano", "solo notas de tu trabajo en VS Code y recordatorios (icono junto al reloj)"),
    ("2", "Concentración", "abre la interfaz en modo investigación y trabajo"),
    ("3", "Hibernación", "solo avisos de texto: recordatorios, correos y noticias importantes"),
    ("4", "Apagado", "no iniciar Mimir hasta que lo abras tú"),
]


def main() -> int:
    os.system("")  # activa los colores ANSI en la consola de Windows
    os.system("title M.I.M.I.R · arranque")
    user = os.environ.get("MIMIR_USER_NAME") or "ti"
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from mimir import config

        user = config.USER_NAME or user
    except Exception:
        pass

    print(BANNER.replace("{user}", user))
    hour = time.localtime().tm_hour
    saludo = "Buenos días" if hour < 12 else "Buenas tardes" if hour < 20 else "Buenas noches"
    print(f"  {B}{saludo}, {user}.{R} ¿Cómo quieres empezar hoy?\n")
    for key, name, desc in OPTIONS:
        print(f"   {G}[{key}]{R} {B}{name:<14}{R} {M}{desc}{R}")
    print()

    deadline = time.time() + TIMEOUT
    last = None
    while True:
        left = int(deadline - time.time())
        if left != last:
            sys.stdout.write(f"\r  Elige 1-4 {M}(en {left:2d} s entro en segundo plano){R} › ")
            sys.stdout.flush()
            last = left
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in "1234":
                name = OPTIONS[int(ch) - 1][1]
                print(f"{G}{ch}{R}\n\n  {C}{name}.{R} {'Hasta luego.' if ch == '4' else 'Iniciando Mimir…'}")
                time.sleep(1.2)
                return int(ch)
        if left <= 0:
            print(f"\n\n  {C}Segundo plano.{R} Iniciando Mimir…")
            time.sleep(1.2)
            return 1
        time.sleep(0.1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(4)
