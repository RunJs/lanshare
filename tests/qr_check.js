/* 二维码自校验：跑 templates/app.js 里的 QRMini，输出模块矩阵。
   用法：node tests/qr_check.js [url]
   返回：{"url","size","version","bits"}，bits 是 size×size 的 "0/1" 串。 */
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(path.join(__dirname, '..', 'templates', 'app.js'), 'utf8');
const start = src.indexOf('const QRMini');
const end = src.indexOf('/* QR-END */', start);
if (start < 0 || end < 0) {
  console.error('在 app.js 里找不到 QRMini 定义或结束标记');
  process.exit(2);
}
const factory = new Function(src.slice(start, end) + '; return QRMini;');
const QRMini = factory();

const url = process.argv[2] || 'http://192.168.120.214:8765/';
const q = QRMini.build(url);
if (!q) {
  console.error('build 返回 null（地址超过 106 字节）');
  process.exit(3);
}
let bits = '';
for (let i = 0; i < q.modules.length; i++) bits += q.modules[i] ? '1' : '0';
process.stdout.write(JSON.stringify({
  url, size: q.size, version: q.version, bits, remainder: q.remainder
}));
