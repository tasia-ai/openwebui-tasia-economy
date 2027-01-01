<?php
declare(strict_types=1);
// Only this file goes in the HTTPS web root. No keys or SQL credentials here.
const ROOT = '/opt/tasia-grid';
ini_set('display_errors', '0');
header('Content-Type: application/json');
header('Cache-Control: no-store, private');
header('X-Content-Type-Options: nosniff');
function deny(int $code): never {
    http_response_code($code);
    exit('{"error":"unavailable"}');
}
if (($_SERVER['HTTPS'] ?? '') !== 'on' || $_SERVER['REQUEST_METHOD'] !== 'POST') deny(403);
try {
    $sig = $_SERVER['HTTP_X_TASIA_SIGNATURE'] ?? '';
    $body = file_get_contents('php://input', false, null, 0, 4097);
    if (!$body || strlen($body)>4096 || !preg_match('/\A[0-9a-f]{128}\z/', $sig)) deny(403);
    $cfg = json_decode(file_get_contents(ROOT.'/gateway.json'), true, 4, JSON_THROW_ON_ERROR);
    $q = json_decode($body, true, 4, JSON_THROW_ON_ERROR);
    $write = in_array($q['action'] ?? '', ['reserve','finish','refund','recover'], true);
    $pub = $cfg[$write ? 'live_public' : 'read_public'] ?? '';
    if (!is_int($q['ts'] ?? null) || abs(time()-$q['ts'])>30
        || !preg_match('/\A[0-9a-f]{32}\z/', $q['nonce'] ?? '')
        || !preg_match('/\A[0-9a-f]{64}\z/', $pub)
        || ($write && ($cfg['live'] !== true || $cfg['simulation_only'] !== false
            || $pub === $cfg['read_public']))
        || !sodium_crypto_sign_verify_detached(hex2bin($sig), "tasia.grid.v2\n".$body, hex2bin($pub))) deny(403);
    // Fixed executable and arguments; JSON input can never select a program.
    $proc = proc_open([$cfg['python'], '-I', '-B', ROOT.'/grid_worker.py'],
        [['pipe','r'],['pipe','w'],['file','/dev/null','a']], $pipes, ROOT);
    if (!is_resource($proc)) deny(503);
    fwrite($pipes[0], $body);
    fclose($pipes[0]);
    $out = stream_get_contents($pipes[1], 524288);
    fclose($pipes[1]);
    if (proc_close($proc)!==0) deny(503);
    $result = json_decode($out, true, 8, JSON_THROW_ON_ERROR);
    if (isset($result['error'])) {
        if ($result['error']==='backend') {
            error_log('Tasia wallet backend: '.$result['kind']);
            deny(502);
        }
        deny(409);
    }
    echo json_encode(['nonce'=>$q['nonce'], 'result'=>$result], JSON_THROW_ON_ERROR);
} catch (Throwable $e) {
    deny(503);
}
