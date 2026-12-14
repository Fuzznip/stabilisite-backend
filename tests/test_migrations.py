"""Guard against colliding or branching Alembic revisions."""
from pathlib import Path
from alembic.config import Config
from alembic.script import ScriptDirectory


def test_migrations_form_a_single_linear_history():
    config = Config()
    config.set_main_option('script_location', str(Path(__file__).resolve().parents[1] / 'migrations'))
    script = ScriptDirectory.from_config(config)
    revisions = list(script.walk_revisions())
    files = list((Path(script.dir) / 'versions').glob('*.py'))
    assert len(revisions) == len(files), 'two migration files share a revision ID'
    assert len(script.get_heads()) == 1, f'multiple migration heads: {script.get_heads()}'
