# GET.route console: a small Python service (no browser), any CPU.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 WZ_DATA_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# Which console version this image is (the newest console commit on GitHub main at
# build time), for the console's Updates tab. Best effort: no network, no version.
RUN python -c "import json,urllib.request as u;r=u.urlopen(u.Request('https://api.github.com/repos/getgroupmy/get.route/commits?path=console&sha=main&per_page=1',headers={'accept':'application/vnd.github+json','user-agent':'get-route-console-build'}),timeout=15);c=json.load(r)[0];open('VERSION.json','w').write(json.dumps({'commit':c['sha'],'date':c['commit']['committer']['date'],'subject':c['commit']['message'].split(chr(10))[0]}))" || echo '{}' > VERSION.json
RUN useradd -r -u 10002 console && mkdir -p /data && chown console /data
USER console
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
