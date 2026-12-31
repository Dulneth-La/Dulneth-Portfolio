"""Run makemigrations without a database connection.

`makemigrations` normally reads `django_migrations` to verify the migration
history is consistent. That is the *only* thing it needs the database for --
the actual diff is computed purely from files on disk and the model classes.

The MongoDB backend has no local server (production uses Atlas), so pointing
at it makes the command time out after 30s. Patching the recorder to report
"nothing applied" skips that one query and leaves the diff untouched, which
lets the Mongo migration set be generated and verified offline.

Usage:  python mk_no_db.py makemigrations portfolio
        python mk_no_db.py makemigrations --check --dry-run

Refuses anything else: with the recorder patched, running `migrate` through
this script would believe every migration was already applied and silently
do nothing.
"""
import os
import sys

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

if len(sys.argv) < 2 or sys.argv[1] != 'makemigrations':
    sys.exit('mk_no_db.py only supports the makemigrations command. '
             'Use manage.py for everything else.')

import django
django.setup()

from django.db.migrations.recorder import MigrationRecorder

# `applied_migrations()` is the sole DB read in the makemigrations path.
MigrationRecorder.applied_migrations = lambda self: set()

from django.core.management import execute_from_command_line

execute_from_command_line(['manage.py', *sys.argv[1:]])
