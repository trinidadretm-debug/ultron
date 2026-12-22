"""Punto de entrada para el ejecutable empaquetado (Ultron.exe)."""
import multiprocessing

from utron_core.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
