import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';
import { writeFile, mkdir } from 'node:fs/promises';

const OUT = 'artifacts/debug';
await mkdir(OUT, { recursive: true });
const chrome = await launchChrome({ port: 9445 });
const shots = [];
async function shot(cdp, name) {
  await sleepMs(150);
  const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' });
  await writeFile(`${OUT}/${name}.png`, Buffer.from(data, 'base64'));
  shots.push(`${OUT}/${name}.png`);
}
try {
  const page = await openPage(chrome.port, 'http://127.0.0.1:8080/_inspect.html', { width: 900, height: 700 });
  const cdp = page.cdp;
  for (let i = 0; i < 80; i++) { if (await evalJs(cdp, 'window.__ready === true')) break; await sleepMs(250); }
  await evalJs(cdp, 'window.stage.orbitAzimuth = window.stage.targetOrbitAzimuth');
  // standard materials, front
  await evalJs(cdp, '__ins.setCam(0, 0.10, 4.2)');
  await shot(cdp, 'front-normal');
  await evalJs(cdp, '__ins.setCam(1.25, 0.10, 4.2)');
  await shot(cdp, 'side-normal');
  await evalJs(cdp, '__ins.setCam(0, 1.30, 4.2)');
  await shot(cdp, 'top-normal');
  // colorized opaque
  await evalJs(cdp, '__ins.colorize(); __ins.setCam(0, 0.10, 4.2)');
  await shot(cdp, 'front-color');
  await evalJs(cdp, '__ins.setCam(1.25, 0.10, 4.2)');
  await shot(cdp, 'side-color');
  await evalJs(cdp, '__ins.setCam(0, 1.30, 4.2)');
  await shot(cdp, 'top-color');
  // translucent
  await evalJs(cdp, '__ins.colorizeTranslucent(); __ins.setCam(1.25, 0.10, 4.2)');
  await shot(cdp, 'side-trans');
  await evalJs(cdp, '__ins.setCam(2.30, 0.10, 4.2)');
  await shot(cdp, 'back34-trans');
  // poses with current rig, side + front
  await evalJs(cdp, '__ins.applyPose(0,8); __ins.setCam(1.25, 0.10, 4.2)');
  await shot(cdp, 'pitch8-side');
  await evalJs(cdp, '__ins.setCam(0, 0.10, 4.2)');
  await shot(cdp, 'pitch8-front');
  await evalJs(cdp, '__ins.applyPose(0,82); __ins.setCam(1.25, 0.10, 4.2)');
  await shot(cdp, 'pitch82-side');
  await evalJs(cdp, '__ins.applyPose(123,45); __ins.setCam(0.2, 0.10, 4.6)');
  await shot(cdp, 'yaw123-frontcam');
  await evalJs(cdp, '__ins.applyPose(-123,45); __ins.setCam(0.2, 0.10, 4.6)');
  await shot(cdp, 'yaw-123-frontcam');
  console.log(shots.join('\n'));
  cdp.close();
} finally {
  await chrome.close();
}
