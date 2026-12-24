// Download only this job's already-uploaded artifact through real Chrome.
// A missing download mark is evidence BLOCKED, never replaced by a synthetic one.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const output = path.resolve(process.argv[2] || '');
const report = {status: 'BLOCKED', browser_download: false, real_internet_source: false};
let browser;
function digest(data) { return crypto.createHash('sha256').update(data).digest('hex'); }
function failure(message, status = 'BLOCKED') {
  const error = new Error(message);
  error.evidenceStatus = status;
  throw error;
}
function safeError(error) {
  return String(error.message || error).replace(/https?:\/\/[^\s'"<>]+/g, '<URL>')
    .replaceAll(process.env.GITHUB_TOKEN || '\0', '<token>');
}
async function api(suffix) {
  const result = await fetch('https://api.github.com/repos/' + process.env.GITHUB_REPOSITORY + suffix, {
    headers: {Authorization: 'Bearer ' + process.env.GITHUB_TOKEN,
      Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'},
    redirect: 'manual'
  });
  return result;
}

(async () => {
  if (!process.argv[2]) failure('An evidence output directory is required.');
  fs.mkdirSync(output, {recursive: true});
  const id = process.env.PPM_ARTIFACT_ID;
  if (!/^\d+$/.test(id || '') || !/^[\w.-]+\/[\w.-]+$/.test(process.env.GITHUB_REPOSITORY || '') ||
      !/^\d+$/.test(process.env.GITHUB_RUN_ID || '') || !process.env.GITHUB_TOKEN)
    failure('The current run artifact ID, repository, run ID and read-only token are required.');
  const metadataResponse = await api('/actions/artifacts/' + id);
  if (!metadataResponse.ok) failure('Artifact metadata returned HTTP ' + metadataResponse.status);
  const metadata = await metadataResponse.json();
  if (String(metadata.id) !== id || String(metadata.workflow_run?.id) !== process.env.GITHUB_RUN_ID)
    failure('Refusing an artifact that does not belong to this workflow run.', 'FAILED');
  if (!/^sha256:[a-f0-9]{64}$/i.test(metadata.digest || ''))
    failure('Artifact digest is not available for byte verification.');
  report.artifact_id = Number(id);
  report.run_id = Number(process.env.GITHUB_RUN_ID);
  report.artifact_sha256 = metadata.digest.slice(7).toLowerCase();
  const redirect = await api('/actions/artifacts/' + id + '/zip');
  if (redirect.status !== 302) failure('Artifact download returned HTTP ' + redirect.status);
  const location = new URL(redirect.headers.get('location'));
  if (location.protocol !== 'https:' || location.username || location.password)
    failure('Artifact redirect is not an HTTPS download.', 'FAILED');
  // The complete signed redirect must never enter public logs or evidence.
  report.source_origin = location.origin;
  const downloads = fs.mkdtempSync(path.join(output, 'browser-download-'));
  const browserEnvironment = {...process.env};
  for (const key of Object.keys(browserEnvironment)) {
    if (/TOKEN|SECRET|PASSWORD|CREDENTIAL/i.test(key)) delete browserEnvironment[key];
  }
  const {chromium} = require('playwright');
  browser = await chromium.launch({channel: 'chrome', headless: false,
    downloadsPath: downloads, env: browserEnvironment,
    ignoreDefaultArgs: ['--disable-client-side-phishing-detection', '--safebrowsing-disable-auto-update']});
  report.browser_version = browser.version();
  const context = await browser.newContext({acceptDownloads: true});
  const page = await context.newPage();
  await page.goto('about:blank');
  const [download] = await Promise.all([page.waitForEvent('download', {timeout: 90000}), page.evaluate(url => {
    const link = document.createElement('a');
    link.href = url;
    link.textContent = 'Download this build artifact';
    document.body.append(link);
    link.click();
  }, location.href)]);
  if (await download.failure()) failure('Chrome reported a failed artifact download.');
  const downloaded = await download.path();
  if (!downloaded || !path.resolve(downloaded).startsWith(downloads + path.sep))
    failure('Chrome did not return an owned local download.', 'FAILED');
  // Move on the same volume rather than saveAs/copy, which could lose ADS.
  const saved = path.join(downloads, 'PowerPlanManager-browser-transport.zip');
  fs.renameSync(downloaded, saved);
  const actual = digest(fs.readFileSync(saved));
  if (actual !== report.artifact_sha256) failure('Downloaded artifact digest differs from GitHub metadata.', 'FAILED');
  report.browser_download = true;
  report.real_internet_source = true;
  report.downloaded_file = path.relative(output, saved).split(path.sep).join('/');
  report.downloaded_sha256 = actual;
  try {
    const zone = fs.readFileSync(saved + ':Zone.Identifier', 'utf8');
    const value = /^ZoneId=(\d+)\s*$/m.exec(zone);
    report.zone_id = value ? Number(value[1]) : null;
    report.zone_stream_sha256 = digest(Buffer.from(zone));
    report.zone_stream_present = true;
  } catch (error) {
    report.zone_stream_present = false;
    report.zone_read_error = error.code || 'read_failed';
  }
  if (report.zone_id !== 3) failure('Real Chrome download did not carry an Internet ZoneId=3 mark.');
  report.status = 'PASS';
})().catch(error => {
  report.status = error.evidenceStatus || 'BLOCKED';
  report.error = safeError(error);
}).finally(async () => {
  if (browser) await browser.close().catch(() => {});
  if (process.argv[2]) {
    fs.mkdirSync(output, {recursive: true});
    fs.writeFileSync(path.join(output, 'browser-download.json'), JSON.stringify(report, null, 2));
  }
  console.log(JSON.stringify({status: report.status, browser_download: report.browser_download,
    artifact_id: report.artifact_id, zone_id: report.zone_id, report: 'browser-download.json', error: report.error}));
  process.exitCode = report.status === 'PASS' ? 0 : report.status === 'FAILED' ? 1 : 2;
});
