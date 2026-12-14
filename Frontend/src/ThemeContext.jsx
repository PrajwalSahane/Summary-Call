import PropTypes from 'prop-types'
import { useState, useEffect } from 'react'
import { authApi } from './api'

import { ThemeContext } from './contexts'

const THEME_KEY = 'pvs_theme'
const USER_KEY = 'pvs_user'
const TOKEN_KEY = 'pvs_token'

function isLoggedIn() {
    try { return Boolean(localStorage.getItem(TOKEN_KEY)) } catch { return false }
}

function readStoredUser() {
    try {
        const raw = localStorage.getItem(USER_KEY)
        return raw ? JSON.parse(raw) : null
    } catch {
        return null
    }
}

function validTheme(value) {
    return value === 'light' || value === 'dark' ? value : null
}

function getInitialTheme() {
    try {
        if (isLoggedIn()) {
            const pref = validTheme(readStoredUser()?.theme_preference)
            if (pref) return pref
        }
        return validTheme(localStorage.getItem(THEME_KEY)) || 'light'
    } catch {
        return 'light'
    }
}

function persistUserTheme(theme) {
    try {
        const raw = localStorage.getItem(USER_KEY)
        if (!raw) return
        const user = JSON.parse(raw)
        if (user.theme_preference === theme) return
        user.theme_preference = theme
        localStorage.setItem(USER_KEY, JSON.stringify(user))
    } catch { /* Keep the selected theme for this session if persistence fails. */ }
}

export function ThemeProvider({ children }) {
    const [theme, setThemeState] = useState(getInitialTheme)

    useEffect(() => {
        document.documentElement.setAttribute('data-theme', theme)
        document.documentElement.style.colorScheme = theme
        try {
            if (isLoggedIn()) {
                persistUserTheme(theme)
            } else {
                localStorage.setItem(THEME_KEY, theme)
            }
        } catch { /* Keep the selected theme for this session if persistence fails. */ }
    }, [theme])

    function setTheme(next) {
        const resolved = validTheme(next) || 'light'
        setThemeState(resolved)
    }

    async function persistThemeToServer(next) {
        if (!isLoggedIn()) return
        try {
            await authApi.updateTheme(next)
            persistUserTheme(next)
        } catch { /* Keep the selected theme for this session if persistence fails. */ }
    }

    function toggle() {
        const next = theme === 'dark' ? 'light' : 'dark'
        const apply = () => {
            setTheme(next)
            persistThemeToServer(next)
        }
        if (typeof document !== 'undefined' && typeof document.startViewTransition === 'function') {
            document.startViewTransition(apply)
            return
        }
        apply()
    }

    return (
        <ThemeContext.Provider value={{ theme, toggle, setTheme }}>
            {children}
        </ThemeContext.Provider>
    )
}



ThemeProvider.propTypes = { children: PropTypes.node }
