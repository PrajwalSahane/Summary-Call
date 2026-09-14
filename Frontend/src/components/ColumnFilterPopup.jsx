import { useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import PropTypes from 'prop-types'
import '../styles/column-filter.css'

export default function ColumnFilterPopup({ anchor, onClose, children }) {
    const popup = useRef(null)

    useLayoutEffect(() => {
        const panel = popup.current
        function position() {
            const rect = anchor.getBoundingClientRect()
            const width = panel.offsetWidth
            const height = panel.offsetHeight
            const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))
            const below = rect.bottom + 8
            const top = below + height <= window.innerHeight - 8
                ? below : Math.max(8, rect.top - height - 8)
            panel.style.left = `${left}px`
            panel.style.top = `${top}px`
        }
        function dismiss(event) {
            if (!panel.contains(event.target) && !anchor.contains(event.target)) onClose()
        }
        function keyboard(event) {
            if (event.key === 'Escape') {
                event.preventDefault()
                onClose()
                anchor.focus()
            }
        }
        function focusOut(event) {
            if (!panel.contains(event.target) && !anchor.contains(event.target)) onClose()
        }
        position()
        panel.querySelector('input, select')?.focus({ preventScroll: true })
        const observer = new ResizeObserver(position)
        observer.observe(panel)
        window.addEventListener('resize', position)
        window.addEventListener('scroll', position, true)
        document.addEventListener('pointerdown', dismiss)
        document.addEventListener('keydown', keyboard)
        document.addEventListener('focusin', focusOut)
        return () => {
            observer.disconnect()
            window.removeEventListener('resize', position)
            window.removeEventListener('scroll', position, true)
            document.removeEventListener('pointerdown', dismiss)
            document.removeEventListener('keydown', keyboard)
            document.removeEventListener('focusin', focusOut)
        }
    }, [anchor, onClose])

    return createPortal(
        <div ref={popup} className="bank-column-filter-popup" id="bank-filters"
            role="dialog" aria-labelledby="bank-filter-title">
            {children}
        </div>, document.body,
    )
}

ColumnFilterPopup.propTypes = {
    anchor: PropTypes.object.isRequired,
    onClose: PropTypes.func.isRequired,
    children: PropTypes.node.isRequired,
}
