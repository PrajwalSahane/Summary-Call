import { useEffect, useRef, useState } from 'react'

function clampPct(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return null
    return Math.min(100, Math.max(0, value))
}

/**
 * Interpolates a displayed progress value toward `target` each frame so discrete
 * poll jumps (e.g. 12 → 45) animate smoothly instead of snapping.
 */
export function useSmoothProgress(target, options = {}) {
    const {
        speed = 0.1,
        epsilon = 0.08,
        monotonic = true,
        indeterminate = false,
    } = options

    const goal = indeterminate ? null : clampPct(target)
    const [display, setDisplay] = useState(() => goal ?? 0)
    const displayRef = useRef(display)
    const goalRef = useRef(goal)
    goalRef.current = goal

    useEffect(() => {
        let rafId = 0

        const tick = (now) => {
            let current = displayRef.current
            const g = goalRef.current

            if (g === null) {
                const pulse = 22 + Math.sin(now / 650) * 14
                current += (pulse - current) * 0.07
            } else {
                let nextGoal = g
                if (monotonic && nextGoal < current && nextGoal !== 0) {
                    nextGoal = current
                }
                const diff = nextGoal - current
                if (Math.abs(diff) <= epsilon) {
                    current = nextGoal
                } else {
                    current += diff * speed
                }
            }

            if (Math.abs(current - displayRef.current) > 0.01) {
                displayRef.current = current
                setDisplay(current)
            }

            const stillAnimating = g === null
                || Math.abs(g - current) > epsilon

            if (stillAnimating) {
                rafId = requestAnimationFrame(tick)
            }
        }

        rafId = requestAnimationFrame(tick)
        return () => cancelAnimationFrame(rafId)
    }, [goal, speed, epsilon, monotonic, indeterminate])

    return display
}
