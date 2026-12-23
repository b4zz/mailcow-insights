<?php // stand-in: the cookie says who, as role:name[:as]
session_start(['use_cookies' => 0]); $p = explode(':', $_COOKIE['MCSESSID']);
$_SESSION = ['mailcow_cc_role' => $p[0], 'mailcow_cc_username' => $p[1] ?? '', 'mailcow_locale' => 'en-gb']; if (isset($p[2])) $_SESSION['dual-login'] = ['username' => 'admin', 'role' => 'admin'];
function session_check() { return true; }
