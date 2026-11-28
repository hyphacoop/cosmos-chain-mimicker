#!/bin/bash
# Lint the Python sources. Outside CI, auto-format first.
if [ ! "$CI" ]
then
    echo "Auto-formatting python"
    python -m autopep8 --in-place --recursive src tests
fi

echo "Linting python"
if ! python -m pylint src tests
then
    echo "Linting python failed"
    exit 1
fi
