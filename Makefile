PYTHON ?= /usr/bin/python3.13
VENV := venv
PY := $(VENV)/bin/python

.PHONY: venv test discover once set-target run install-service uninstall-service restart logs status

venv: $(PY)

$(PY):
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install -r requirements.txt
	$(VENV)/bin/pip install -r requirements-dev.txt

test: venv
	$(PY) -m pytest -q

discover: venv
	$(PY) -m bfour_thermometer.main --discover

once: venv
	$(PY) -m bfour_thermometer.main --once -v

# Write a cooking target to the base and exit: make set-target C=49
C ?= 49
set-target: venv
	$(PY) -m bfour_thermometer.main --set-target $(C)

run: venv
	$(PY) -m bfour_thermometer.main -v

install-service: venv
	mkdir -p $(HOME)/.config/systemd/user
	cp systemd/bfour-thermometer.service $(HOME)/.config/systemd/user/
	systemctl --user daemon-reload
	systemctl --user enable --now bfour-thermometer.service

uninstall-service:
	-systemctl --user disable --now bfour-thermometer.service
	-rm -f $(HOME)/.config/systemd/user/bfour-thermometer.service
	systemctl --user daemon-reload

restart:
	systemctl --user restart bfour-thermometer.service

logs:
	journalctl --user -u bfour-thermometer.service -f

status:
	systemctl --user status bfour-thermometer.service --no-pager
