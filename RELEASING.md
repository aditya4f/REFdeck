# Releasing REFdeck

The version lives in exactly one place: `__version__` in `refdeck/__init__.py`
(`pyproject.toml` reads it dynamically). PyPI and TestPyPI never accept the same
version twice, so bump it before every upload.

## One-time setup: TestPyPI Trusted Publishing

No API tokens are used. GitHub Actions authenticates to TestPyPI with OIDC.

1. Create or sign in to an account at <https://test.pypi.org> and enable 2FA.
2. Open <https://test.pypi.org/manage/account/publishing/> and add a
   **pending publisher** (this also reserves the name `refdeck` on TestPyPI):
   - PyPI project name: `refdeck`
   - Owner: `aditya4f`
   - Repository name: `REFdeck`
   - Workflow name: `publish-testpypi.yml`
   - Environment name: `testpypi`
3. In GitHub: **Settings → Environments → New environment** named `testpypi`.
   Recommended: add yourself as a *required reviewer* and limit deployment
   branches/tags to `main` and `v*`, so every upload needs a manual approval.

## Releasing to TestPyPI

1. Make sure `main` is green in the **Build & validate distributions** workflow.
2. Confirm `__version__` is a version not yet on TestPyPI
   (the workflow also refuses an existing version).
3. GitHub → **Actions → Publish to TestPyPI → Run workflow** on `main`.
4. The workflow builds, runs `twine check --strict`, verifies contents and
   entry points, smoke-tests the exact wheel (including a real image upload),
   then waits for approval of the `testpypi` environment before uploading.
5. Verify from a clean environment:

   ```bash
   python3 -m venv /tmp/refdeck-testpypi
   /tmp/refdeck-testpypi/bin/python -m pip install \
       --index-url https://test.pypi.org/simple/ --no-deps refdeck==<version>
   /tmp/refdeck-testpypi/bin/refdeck --version
   /tmp/refdeck-testpypi/bin/python -I .github/scripts/smoke_installed.py
   ```

   Repeat at least on Termux (`pkg install python` first) and one desktop OS.

## Releasing to PyPI

Not automated yet. Once TestPyPI looks right, repeat the Trusted Publishing
setup on <https://pypi.org> (environment name `pypi`) and add an equivalent
workflow pointed at the default PyPI repository URL, triggered by a `v*` tag.
