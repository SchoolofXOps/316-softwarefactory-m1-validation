# migrations

Schema changes for databases that already exist, one file per change, applied in numeric order
(`0001_initial.sql`, `0002_...sql`, and so on).

A fresh database is created from `SCHEMA` in `app/db.py`, so a schema change has two parts: the
new migration file, and the same change in `SCHEMA`.
