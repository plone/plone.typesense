# Developing plone.typesense

From the repository root, install the test dependencies and run the local suite:

```sh
uv sync --frozen --extra test
.venv/bin/python -m pytest
```

See [Running the tests](docs/testing.md) for the disposable Typesense server,
Docker provisioning checks and benchmarks. See [Adding and updating translations](src/plone/typesense/locales/README.md) for the translation workflow.

Build the [documentation](docs/index.md) with `tox -e docs`.

## Legacy development buildout

With `plonecli`, run `plonecli build` followed by `plonecli serve`. Use
`plonecli build --clear` only if you want to recreate the virtual environment.

To set up buildout manually:

```sh
python3 -m venv venv
./venv/bin/python -m pip install -r requirements.txt
./bin/buildout bootstrap
./bin/buildout
./bin/instance fg
```

Run `tox -l` to list the available environments, `tox -e NAME` to run a
specific one or `tox` to run the default set.
