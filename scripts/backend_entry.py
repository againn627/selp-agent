"""Frozen executable entry point for the Selp Agent backend."""

from multiprocessing import freeze_support

from selp_agent.server import main


if __name__ == "__main__":
    freeze_support()
    main()
