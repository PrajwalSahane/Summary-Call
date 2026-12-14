import { useState, useCallback, useEffect, useRef } from 'react'
import PropTypes from 'prop-types'
import { AnimatePresence, motion } from 'framer-motion'
import { CheckCircle2, AlertCircle, Info, TriangleAlert, X } from 'lucide-react'

import { ToastContext } from './contexts'
const icons = { success: CheckCircle2, error: AlertCircle, info: Info, warning: TriangleAlert }
export function ToastProvider({ children }) {
    const [toasts, setToasts] = useState([])
    const timers = useRef(new Map())
    const nextId = useRef(0)
    const dismiss = useCallback((id) => {
        clearTimeout(timers.current.get(id))
        timers.current.delete(id)
        setToasts((current) => current.filter((toast) => toast.id !== id))
    }, [])
    const push = useCallback(
        (msg, type = 'info', dur = 6000) => {
            const id = ++nextId.current
            setToasts((current) => [...current, { id, msg, type }])
            timers.current.set(
                id,
                setTimeout(() => dismiss(id), dur),
            )
        },
        [dismiss],
    )
    useEffect(() => {
        const pending = timers.current
        return () => {
            pending.forEach(clearTimeout)
            pending.clear()
        }
    }, [])
    return (
        <ToastContext.Provider value={push}>
            {children}
            <div className="toast-wrap" aria-label="Notifications">
                <AnimatePresence>
                    {toasts.map((toast) => {
                        const Icon = icons[toast.type] || Info
                        return (
                            <motion.div
                                key={toast.id}
                                className={`toast ${toast.type}`}
                                role={toast.type === 'error' ? 'alert' : 'status'}
                                initial={{ opacity: 0, x: 30 }}
                                animate={{ opacity: 1, x: 0 }}
                                exit={{ opacity: 0, x: 30 }}
                                transition={{ duration: 0.2 }}
                            >
                                <Icon size={18} aria-hidden="true" />
                                <span>{toast.msg}</span>
                                <button
                                    className="icon-button"
                                    aria-label="Dismiss notification"
                                    onClick={() => dismiss(toast.id)}
                                >
                                    <X size={15} />
                                </button>
                            </motion.div>
                        )
                    })}
                </AnimatePresence>
            </div>
        </ToastContext.Provider>
    )
}
ToastProvider.propTypes = { children: PropTypes.node }
