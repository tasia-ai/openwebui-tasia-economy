ARG BASE
FROM ${BASE}
WORKDIR /app/backend
RUN python -m pip install --no-cache-dir 'PyMySQL>=1.1.1,<2'
COPY overlay.py tasia_admin.py tasia_guard.py tasia_economy.py manager.py manager.html ui.css ui.js ./
COPY grid_client.py grid_ledger.py resident.html resident.js resident.css usage.js tasia_media.py tasia_answers.py tasia_units.py tasia_context.py ./
RUN python overlay.py
