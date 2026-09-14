import PropTypes from 'prop-types'
import { useSmoothProgress } from './hooks/useSmoothProgress'

export function SmoothProgressBlock({
    value = 0,
    indeterminate = false,
    label,
    active = true,
    color = 'var(--indigo)',
    height = 7,
    className = '',
    style,
}) {
    const display = useSmoothProgress(value, { indeterminate, monotonic: true })
    const scale = Math.min(1, Math.max(0, display / 100))
    const rounded = Math.round(display)

    return (
        <div className={className} style={style}>
            <div
                className={`progress-bar${active ? ' progress-bar--active' : ''}${indeterminate ? ' progress-bar--indeterminate' : ''}`}
                style={{ height }}
                role="progressbar"
                aria-label={typeof label === 'string' ? label : undefined}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={indeterminate ? undefined : rounded}
            >
                <div
                    className="progress-bar__fill"
                    style={{
                        transform: `scaleX(${scale})`,
                        background: color.startsWith('linear') ? color : undefined,
                        '--progress-fill': color.startsWith('linear') ? undefined : color,
                    }}
                />
            </div>
            {label != null && (
                <div className="progress-label" style={{ marginTop: 5 }}>
                    <span>{label}</span>
                    {!indeterminate && (
                        <span className="progress-label__pct">{rounded}%</span>
                    )}
                </div>
            )}
        </div>
    )
}

SmoothProgressBlock.propTypes = { value: PropTypes.number, indeterminate: PropTypes.bool, label: PropTypes.node, active: PropTypes.bool, color: PropTypes.string, height: PropTypes.number, className: PropTypes.string, style: PropTypes.object }
