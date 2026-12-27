import { createRequire } from "node:module";
import path from "node:path";

const USAGE =
  "Usage: node page-check.mjs URL [--project DIR] [--resolve HOST=IP] [--chrome PATH] [--wait MS]";

const VIEWPORTS = [
  {
    name: "mobile",
    viewport: { width: 390, height: 844 },
    isMobile: true,
    deviceScaleFactor: 3,
  },
  {
    name: "desktop",
    viewport: { width: 1440, height: 900 },
    isMobile: false,
    deviceScaleFactor: 1,
  },
];

function failUsage(message) {
  console.error(`${message}\n${USAGE}`);
  process.exit(2);
}

function parseArgs(argv) {
  const opts = {
    url: "",
    project: process.cwd(),
    resolve: null,
    chrome: undefined,
    wait: 0,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") {
      console.log(USAGE);
      process.exit(0);
    }
    if (!arg.startsWith("-")) {
      if (opts.url) {
        failUsage(`Unexpected argument: ${arg}`);
      }
      opts.url = arg;
      continue;
    }

    const eq = arg.indexOf("=");
    const flag = eq === -1 ? arg : arg.slice(0, eq);
    const hasInline = eq !== -1;
    const readValue = () => {
      if (hasInline) return arg.slice(eq + 1);
      if (i + 1 >= argv.length) failUsage(`Missing value for ${flag}`);
      i += 1;
      return argv[i];
    };

    if (flag === "--project") {
      opts.project = readValue();
      if (!opts.project) failUsage("Missing value for --project");
    } else if (flag === "--resolve") {
      const raw = readValue();
      const sep = raw.indexOf("=");
      const host = sep === -1 ? "" : raw.slice(0, sep);
      const ip = sep === -1 ? "" : raw.slice(sep + 1);
      if (!host || !ip || /[\s,]/.test(host) || /[\s,]/.test(ip)) {
        failUsage(`Invalid --resolve value (expected HOST=IP): ${raw}`);
      }
      opts.resolve = { host, ip };
    } else if (flag === "--chrome") {
      opts.chrome = readValue();
      if (!opts.chrome) failUsage("Missing value for --chrome");
    } else if (flag === "--wait") {
      const raw = readValue();
      if (!/^\d+$/.test(raw)) {
        failUsage(
          `Invalid --wait value (expected non-negative integer): ${raw}`,
        );
      }
      opts.wait = Number(raw);
    } else {
      failUsage(`Unknown option: ${flag}`);
    }
  }

  if (!opts.url) {
    failUsage("Missing URL");
  }
  let parsed;
  try {
    parsed = new URL(opts.url);
  } catch {
    failUsage(`Invalid URL: ${opts.url}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    failUsage(`Unsupported URL protocol: ${parsed.protocol}`);
  }

  return opts;
}

function loadChromium(projectDir) {
  const pkgPath = path.join(path.resolve(projectDir), "package.json");
  const req = createRequire(pkgPath);
  for (const name of ["playwright", "@playwright/test"]) {
    try {
      const mod = req(name);
      if (mod?.chromium) return mod.chromium;
    } catch (err) {
      if (err?.code !== "MODULE_NOT_FOUND") {
        throw err;
      }
    }
  }
  return null;
}

async function run() {
  const opts = parseArgs(process.argv.slice(2));
  const chromium = loadChromium(opts.project);
  if (!chromium) {
    console.error(
      `Playwright not found in ${opts.project}: pass --project DIR containing playwright or @playwright/test, or run npm i -D playwright there.`,
    );
    process.exit(1);
  }

  const launchArgs = opts.resolve
    ? [`--host-resolver-rules=MAP ${opts.resolve.host} ${opts.resolve.ip}`]
    : [];

  let browser;
  try {
    browser = await chromium.launch({
      executablePath: opts.chrome,
      args: launchArgs,
    });
  } catch (err) {
    const msg = String(err?.message || err);
    if (
      msg.includes("Executable doesn't exist") ||
      msg.includes("ENOENT") ||
      msg.includes("browserType.launch")
    ) {
      console.error(
        "Chromium browser not found: run npx playwright install chromium or pass --chrome PATH.",
      );
      process.exit(1);
    }
    console.error(`Failed to launch Chromium: ${msg.split("\n")[0]}`);
    process.exit(1);
  }

  let failed = false;
  try {
    for (const spec of VIEWPORTS) {
      const context = await browser.newContext({
        viewport: spec.viewport,
        isMobile: spec.isMobile,
        deviceScaleFactor: spec.deviceScaleFactor,
        ignoreHTTPSErrors: Boolean(opts.resolve),
      });
      try {
        const page = await context.newPage();
        const consoleErrors = [];
        const pageErrors = [];
        const failedResponses = [];

        page.on("console", (msg) => {
          if (msg.type() === "error") {
            consoleErrors.push(msg.text().slice(0, 200));
          }
        });
        page.on("pageerror", (err) => {
          pageErrors.push(err.message.slice(0, 200));
        });
        page.on("response", (res) => {
          if (res.status() >= 400) {
            failedResponses.push({
              status: res.status(),
              url: res.url().slice(0, 200),
            });
          }
        });

        await page.goto(opts.url, { waitUntil: "load" });
        if (opts.wait > 0) {
          await page.waitForTimeout(opts.wait);
        }

        const info = await page.evaluate(() => ({
          title: document.title,
          h1:
            document.querySelector("h1")?.innerText?.trim().slice(0, 120) ??
            null,
          imagesLoaded: [...document.images].filter(
            (img) => img.complete && img.naturalWidth > 0,
          ).length,
          imagesTotal: document.images.length,
          horizontalScroll:
            document.documentElement.scrollWidth > window.innerWidth + 1,
        }));

        const row = {
          size: spec.name,
          viewport: `${spec.viewport.width}x${spec.viewport.height}`,
          ...info,
          consoleErrors,
          pageErrors,
          failedResponses,
        };
        console.log(JSON.stringify(row));

        if (
          info.horizontalScroll ||
          consoleErrors.length > 0 ||
          pageErrors.length > 0 ||
          failedResponses.length > 0
        ) {
          failed = true;
        }
      } finally {
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }

  process.exit(failed ? 1 : 0);
}

run().catch((err) => {
  console.error(String(err?.message || err).split("\n")[0]);
  process.exit(1);
});
