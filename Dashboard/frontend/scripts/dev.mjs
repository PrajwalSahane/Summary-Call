import http from "node:http";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const root = fileURLToPath(new URL("../", import.meta.url));
const assets = new Map([
  ["/", "text/html"],
  ["/index.html", "text/html"],
  ["/app.js", "text/javascript"],
  ["/format.js", "text/javascript"],
  ["/styles.css", "text/css"],
  ["/favicon.svg", "image/svg+xml"],
]);
const port = Number(process.env.PORT || 5174);
const backendPort = Number(process.env.DASHBOARD_BACKEND_PORT || 8011);
http
  .createServer(async (req, res) => {
    if (req.url.startsWith("/api/")) {
      const upstream = http.request(
        {
          hostname: "127.0.0.1",
          port: backendPort,
          path: req.url,
          method: req.method,
          headers: { ...req.headers, host: `127.0.0.1:${backendPort}` },
        },
        (response) => {
          res.writeHead(response.statusCode, response.headers);
          response.pipe(res);
        },
      );
      upstream.on("error", () => {
        if (!res.headersSent)
          res.writeHead(502, { "Content-Type": "application/json" });
        res.end(
          '{"detail":"Dashboard backend is unavailable. Start it on port 8011."}',
        );
      });
      req.pipe(upstream);
      return;
    }
    const pathname = new URL(req.url, "http://localhost").pathname;
    if (!assets.has(pathname)) {
      res.writeHead(404);
      res.end("Not found");
      return;
    }
    try {
      const body = await readFile(
        root + (pathname === "/" ? "index.html" : pathname.slice(1)),
      );
      res.writeHead(200, {
        "Content-Type": assets.get(pathname),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy":
          "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
      });
      res.end(body);
    } catch {
      res.writeHead(404);
      res.end("Asset unavailable");
    }
  })
  .listen(port, "127.0.0.1", () =>
    console.log(`Accounting Ops frontend: http://127.0.0.1:${port}`),
  );
