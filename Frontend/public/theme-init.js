try {
    var t = 'light';
    var user = null;
    try { user = JSON.parse(localStorage.getItem('pvs_user') || 'null'); } catch { user = null; }
    if (user && (user.theme_preference === 'dark' || user.theme_preference === 'light')) {
        t = user.theme_preference;
    } else {
        t = localStorage.getItem('pvs_theme') || 'light';
    }
    document.documentElement.setAttribute('data-theme', t);
    document.documentElement.style.colorScheme = t;
} catch {
    document.documentElement.setAttribute('data-theme', 'light');
    document.documentElement.style.colorScheme = 'light';
}
