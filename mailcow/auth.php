<?php
// Insights: nginx auth_request target, run by mailcow's php-fpm.
//
// Reuses mailcow's own session code (cookie name, lifetime, user-agent binding),
// so an Insights request is allowed exactly when the mailcow UI would be.
// Answers 204 with the user, role, visible domains and language as headers, or 401, or 403 for "log in as".
// Lives outside the web root (mounted at /insights/auth.php) and is only
// reachable through the internal /_insights_auth location.

header('Cache-Control: no-store');

function deny() {
  http_response_code(401);
  exit;
}

$_SERVER['DOCUMENT_ROOT'] = '/web';
require_once '/web/inc/vars.inc.php';
if (file_exists('/web/inc/vars.local.inc.php')) {
  include_once '/web/inc/vars.local.inc.php';
}

// Only a browser session counts; nginx also blanks X-API-Key before calling us.
if (empty($_COOKIE[$SESSION_NAME])) {
  deny();
}

try {
  $pdo = new PDO($database_type . ":unix_socket=" . $database_sock . ";dbname=" . $database_name,
    $database_user, $database_pass, array(
      PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
      PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
      PDO::ATTR_EMULATE_PREPARES => false,
    ));
} catch (PDOException $e) {
  http_response_code(500);
  exit;
}

require_once '/web/inc/sessions.inc.php';

$role = $_SESSION['mailcow_cc_role'] ?? '';
$user = $_SESSION['mailcow_cc_username'] ?? '';
$lang = substr(preg_replace('/[^a-z]/', '', strtolower((string)($_SESSION['mailcow_locale'] ?? ''))), 0, 2);

if ($user === '' || !in_array($role, array('admin', 'domainadmin', 'user'), true) ||
    !empty($_SESSION['mailcow_cc_api']) ||
    !empty($_SESSION['pending_tfa_setup']) ||
    !empty($_SESSION['pending_pw_update']) ||
    session_check() !== true) {
  deny();
}

// "Log in as": an administrator in somebody else's mailbox. Only the owner may look through it and clean it up here.
if (!empty($_SESSION['dual-login'])) {
  http_response_code(403);
  exit;
}

$domains = array();
if ($role === 'admin') {
  $stmt = $pdo->prepare("SELECT 1 FROM `admin` WHERE `username` = :u AND `superadmin` = 1 AND `active` = 1");
  $stmt->execute(array(':u' => $user));
  if (!$stmt->fetch()) deny();
}
elseif ($role === 'domainadmin') {
  $stmt = $pdo->prepare("SELECT 1 FROM `admin` WHERE `username` = :u AND `active` = 1");
  $stmt->execute(array(':u' => $user));
  if (!$stmt->fetch()) deny();
  // Same rule as mailcow's hasDomainAccess(): active assignments to existing domains.
  $stmt = $pdo->prepare("SELECT da.`domain` FROM `domain_admins` da
    JOIN `domain` d ON d.`domain` = da.`domain`
    WHERE da.`username` = :u AND da.`active` = 1 ORDER BY da.`domain`");
  $stmt->execute(array(':u' => $user));
  foreach ($stmt->fetchAll() as $row) {
    $domains[] = strtolower($row['domain']);
  }
}
else {
  $stmt = $pdo->prepare("SELECT `domain` FROM `mailbox` WHERE `username` = :u AND `active` = 1");
  $stmt->execute(array(':u' => $user));
  $row = $stmt->fetch();
  if (!$row) deny();
  $domains[] = strtolower($row['domain']);
}

session_write_close();
// Grafana shows every domain, so only administrators get in. nginx signs them in with X-Insights-Grafana, which nobody
// else ever gets; the prefix keeps mailcow's "admin" apart from Grafana's own.
if ($role === 'admin') {
  header('X-Insights-Grafana: mailcow-' . strtolower($user));
}
elseif (($_SERVER['INSIGHTS_ONLY'] ?? '') === 'admin') {
  http_response_code(403);
  exit;
}
header('X-Insights-User: ' . strtolower($user));
header('X-Insights-Role: ' . $role);
header('X-Insights-Domains: ' . implode(',', $domains));
header('X-Insights-Lang: ' . $lang);
http_response_code(204);
