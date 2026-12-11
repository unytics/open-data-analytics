# The MCP server of Open Data Analytics, for Cloud Run. Built from the root of the repository, which it copies in
# the same layout: the server imports scripts/catalog.py and scripts/validate.py (the rules of the gallery), and reads
# sources/, data/ (the mirrors) and artifacts/ (which sources each dashboard uses).
#
#   docker build -f mcp/Dockerfile -t opendata-mcp .
#   docker run --rm -p 8080:8080 -e PUBLIC_URL=http://localhost:8080/mcp opendata-mcp     # http://localhost:8080/mcp
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    PUBLIC_URL=https://opendata.unytics.io/mcp \
    ODA_REPO_ROOT=/app \
    ODA_CACHE_DIR=/tmp/oda-mcp-cache
WORKDIR /app
COPY mcp/requirements.txt mcp/requirements.txt
RUN pip install --no-cache-dir -r mcp/requirements.txt
COPY scripts/catalog.py scripts/validate.py scripts/bi-components.tags.json scripts/
COPY sources/ sources/
COPY data/ data/
COPY artifacts/ artifacts/
COPY mcp/oda_mcp/ mcp/oda_mcp/
# The reference of the tags and the catalog load once here: a broken catalog fails the build, not the first call
RUN python -c "import sys; sys.path.insert(0, 'mcp'); from oda_mcp.repo import Repository; r = Repository(); print(len(r.sources), 'sources', len(r.tags), 'tags')"
USER nobody
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn oda_mcp.server:app --app-dir mcp --host 0.0.0.0 --port \"$PORT\" --no-server-header --proxy-headers --forwarded-allow-ips '*'"]
