# Releasing REFdeck

The version lives in exactly one place: `__version__` in `refdeck/__init__.py`
(`pyproject.toml` reads it dynamically). PyPI and TestPyPI never accept the same
version twice, so bump it before every upload to the same index (TestPyPI and
PyPI keep separate histories, so a version tested on TestPyPI can be released
unchanged on PyPI).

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

## One-time setup: PyPI Trusted Publishing

PyPI is a separate service from TestPyPI, with its own account and publisher.

1. Create or sign in to an account at <https://pypi.org> and enable 2FA.
2. Open <https://pypi.org/manage/account/publishing/> and add a
   **pending publisher** (this also reserves the name `refdeck` on PyPI):
   - PyPI project name: `refdeck`
   - Owner: `aditya4f`
   - Repository name: `REFdeck`
   - Workflow name: `publish-pypi.yml`
   - Environment name: `pypi`
3. In GitHub: **Settings → Environments → New environment** named `pypi`:
   - **Required reviewers**: add yourself (enable *Prevent self-review* only if
     another maintainer can approve).
   - **Deployment branches and tags**: *Selected branches and tags*, add a
     tag rule `v*`. Remove any branch rules.
4. Recommended: **Settings → Rules → Rulesets → New tag ruleset** targeting
   `v*` that restricts creation, update and deletion to maintainers, so release
   tags cannot be moved or created by others.

## Releasing to PyPI

`.github/workflows/publish-pypi.yml` runs only when a `v*` tag is pushed:

| Job | What it guarantees |
| --- | --- |
| `validate` | Tag matches `vX.Y.Z` (optionally `aN`/`bN`/`rcN`/`.postN`), equals `v` + `refdeck.__version__`, the tagged commit is on `main`, and the version is not already on PyPI. |
| `build` | Builds once, `twine check --strict`, exact file names, contents and all six entry points; records SHA-256 in the run summary. |
| `smoke` | Installs that exact wheel on Linux, macOS and Windows and runs the smoke test (including a real image upload). |
| `publish` | Waits for approval of the `pypi` environment, then uploads with Trusted Publishing. Only this job has `id-token: write`. |

Steps:

1. Set `__version__` in `refdeck/__init__.py`, commit, and push to `main`.
2. Wait for **Build & validate distributions** to pass on `main`
   (optionally publish the same version to TestPyPI first).
3. Tag that commit and push the tag:

   ```bash
   git tag -a v<version> -m "REFdeck <version>"
   git push origin v<version>
   ```

4. **Actions → Publish to PyPI**: check the run, then **Review deployments →
   Approve** for `pypi`. Nothing is uploaded until you approve.
5. Verify from a clean environment:

   ```bash
   python3 -m venv /tmp/refdeck-pypi
   /tmp/refdeck-pypi/bin/python -m pip install refdeck==<version>
   /tmp/refdeck-pypi/bin/refdeck --version
   /tmp/refdeck-pypi/bin/python -I .github/scripts/smoke_installed.py
   ```

   Repeat on Termux and one desktop OS. Optionally create a GitHub Release
   from the tag.

If validation fails, fix the cause and re-tag (delete the bad tag first with
`git push origin :refs/tags/v<version>` and `git tag -d v<version>`). A file
uploaded to PyPI can never be replaced: if a release is broken, *yank* it on
PyPI and release a new version (e.g. `0.1.1` or `0.1.0.post1`).
