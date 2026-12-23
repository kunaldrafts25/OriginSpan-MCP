FROM python:3.13-slim AS runtime
WORKDIR /opt/diamond
COPY pyproject.toml README_PYPI.md ./
COPY scripts/resolve_docker_extras.py ./scripts/resolve_docker_extras.py
ARG ORIGINSPAN_EXTRAS=
ARG DIAMOND_EXTRAS=
RUN python scripts/resolve_docker_extras.py
COPY src ./src
RUN pip install --no-deps --no-build-isolation . && useradd --create-home --uid 10001 diamond && mkdir /state && chown diamond /state
COPY LICENSE THIRD_PARTY_NOTICES.md ./
USER diamond
ENV DIAMOND_STATE=/state DIAMOND_TEST_DIR=/state/tests PYTHONDONTWRITEBYTECODE=1
EXPOSE 8765
ENTRYPOINT ["python", "-I", "-m", "originspan"]
CMD ["serve", "--transport", "http", "--host", "0.0.0.0"]

FROM runtime AS test
USER root
RUN pip install --no-cache-dir pytest==8.4.2
COPY tests ./tests
COPY scripts ./scripts
COPY render.yaml Dockerfile.render ./
COPY evaluations/fixtures ./evaluations/fixtures
USER diamond

FROM runtime AS production
