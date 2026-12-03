import { launchChrome, openPage, evalJs, sleepMs } from './cdp.js';
import { writeFile } from 'node:fs/promises';

const URL = 'http://127.0.0.1:8080/_inspect.html';
const chrome = await launchChrome({ port: 9444 });
try {
  const page = await openPage(chrome.port, URL, { width: 1000, height: 800 });
  const cdp = page.cdp;
  let ready = false;
  for (let i = 0; i < 80; i++) {
    ready = await evalJs(cdp, 'window.__ready === true');
    if (ready) break;
    await sleepMs(250);
  }
  console.log('ready', ready);
  if (!ready) process.exit(2);
  const out = {};
  out.boxes = await evalJs(cdp, `(() => ({ foundation: __ins.boxFor('foundation'), central: __ins.boxFor('central'), head: __ins.boxFor('head') }))()`);
  out.rest = await evalJs(cdp, '__ins.matrices()');
  out.restVerify = await evalJs(cdp, '__ins.verify()');
  out.centralSlices = await evalJs(cdp, `__ins.slices('central', 1, 0.0125)`);
  out.headSlices = await evalJs(cdp, `__ins.slices('head', 1, 0.0125)`);
  out.baseSlices = await evalJs(cdp, `__ins.slices('foundation', 1, 0.0125)`);
  out.poseYaw123 = await evalJs(cdp, '__ins.applyPose(123,45)');
  out.posePitch8 = await evalJs(cdp, '__ins.applyPose(0,8)');
  out.posePitch82 = await evalJs(cdp, '__ins.applyPose(0,82)');
  // restore
  await evalJs(cdp, '__ins.applyPose(0,45)');
  await writeFile('artifacts/debug-inspect.json', JSON.stringify(out, null, 1));
  console.log(JSON.stringify({
    boxes: out.boxes,
    rest: out.rest,
    restVerify: out.restVerify,
    poseYaw123: out.poseYaw123,
    posePitch8: out.posePitch8,
    posePitch82: out.posePitch82,
  }, null, 1));
  const compact = (s) => s.map((b) => `${b.y}: n${b.n} x[${b.x}] z[${b.z}] c(${b.cx},${b.cz})`);
  console.log('CENTRAL SLICES\n' + compact(out.centralSlices).join('\n'));
  console.log('HEAD SLICES\n' + compact(out.headSlices).join('\n'));
  console.log('BASE SLICES\n' + compact(out.baseSlices).join('\n'));
  cdp.close();
} finally {
  await chrome.close();
}
