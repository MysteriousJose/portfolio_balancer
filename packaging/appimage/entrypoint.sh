#! /bin/bash
# Launch the desktop app: `python -m portfolio_balancer gui` plus whatever
# arguments the caller passed (e.g. `PortfolioBalancer.AppImage --self-test`
# for the headless CI probe). The module form is used because the recipe's
# `local+` bundling copies the package tree without console scripts.
#
# PyGObject bundle (issue #53): the gi bindings are a C extension with no
# manylinux wheels, so scripts/build-pygobject.sh builds them for the bundled
# Python in a manylinux container and they ride along as --extra-data.
# PYTHONPATH points at them; LD_LIBRARY_PATH carries pygobject/lib, whose
# only contents are libffi.so.6 (37KB — the one dependency modern distros no
# longer ship). Everything else the window needs — glib, girepository, Gtk,
# WebKit2 and their typelibs — comes from the system (docs/desktop.md).
# Missing entries are harmless: the headless --self-test path ignores both.
export PYTHONPATH="${APPDIR}/pygobject/site-packages${PYTHONPATH:+:${PYTHONPATH}}"
export LD_LIBRARY_PATH="${APPDIR}/pygobject/lib${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"
{{ python-executable }} -u -m portfolio_balancer gui "$@"
