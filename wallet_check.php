<?php
declare(strict_types=1);
// Simulation only. Replace the placeholder with the WebUI Ed25519 PUBLIC key.
const PUBLIC_KEY_HEX = 'REPLACE_WITH_PUBLIC_KEY_HEX';
const MONEY_INI = '/etc/tasia/wallet-reader.ini';

ini_set('display_errors', '0');
header('Content-Type: application/json');
header('Cache-Control: no-store, private');
header('X-Content-Type-Options: nosniff');

function rejectCheck(int $code): never {
    http_response_code($code);
    exit('{"error":"unavailable"}');
}

if (($_SERVER['HTTPS'] ?? '') !== 'on' || $_SERVER['REQUEST_METHOD'] !== 'POST') {
    rejectCheck(403);
}
try {
    $sig = $_SERVER['HTTP_X_TASIA_SIGNATURE'] ?? '';
    $body = file_get_contents('php://input', false, null, 0, 513);
    if (!preg_match('/\A[0-9a-f]{128}\z/', $sig) || !$body || strlen($body) > 512
        || !sodium_crypto_sign_verify_detached(hex2bin($sig), "tasia.wallet.v1\n".$body, hex2bin(PUBLIC_KEY_HEX))) {
        rejectCheck(403);
    }
    $q = json_decode($body, true, 4, JSON_THROW_ON_ERROR);
    if (!is_int($q['ts'] ?? null) || abs(time() - $q['ts']) > 30
        || !preg_match('/\A[0-9a-f]{32}\z/', $q['nonce'] ?? '')
        || !preg_match('/\A[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\z/', $q['avatar'] ?? '')
        || !is_int($q['required'] ?? null) || $q['required'] < 1) {
        rejectCheck(403);
    }
    // Never use the remote host from grid configuration. No client-controlled SQL.
    $cfg = [];
    foreach (@file(MONEY_INI, FILE_IGNORE_NEW_LINES) ?: [] as $line) {
        if (preg_match('/^\s*(username|password|database|port)\s*=\s*(.*)$/i', $line, $m)) {
            $cfg[strtolower($m[1])] = trim($m[2], " \t\"'");
        }
    }
    if (($cfg['database'] ?? '') !== 'money' || ($cfg['port'] ?? '') !== '3306'
        || empty($cfg['username']) || empty($cfg['password'])) {
        rejectCheck(503);
    }
    $db = new PDO('mysql:host=127.0.0.1;port=3306;dbname=money;charset=utf8mb4',
        $cfg['username'], $cfg['password'], [
            PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_EMULATE_PREPARES => false,
            PDO::ATTR_TIMEOUT => 3,
            PDO::MYSQL_ATTR_MULTI_STATEMENTS => false,
        ]);
    $db->exec('START TRANSACTION READ ONLY');
    $stmt = $db->prepare('SELECT `balance` >= ? FROM `balances` WHERE `user` = ? LIMIT 2');
    $stmt->bindValue(1, $q['required'], PDO::PARAM_INT);
    $stmt->bindValue(2, $q['avatar'], PDO::PARAM_STR);
    $stmt->execute();
    $rows = $stmt->fetchAll(PDO::FETCH_COLUMN);
    $db->exec('ROLLBACK');
    echo json_encode(['nonce' => $q['nonce'], 'sufficient' => count($rows) === 1 && (int)$rows[0] === 1]);
} catch (Throwable $e) {
    rejectCheck(503);
}
