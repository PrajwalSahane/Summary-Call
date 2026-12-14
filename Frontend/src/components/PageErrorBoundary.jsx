import { Component } from 'react'
import PropTypes from 'prop-types'
import { AlertCircle, RefreshCw } from 'lucide-react'
import { appPath } from '../config.js'

export default class PageErrorBoundary extends Component {
    state = { failed: false }
    static getDerivedStateFromError() {
        return { failed: true }
    }
    componentDidUpdate(previous) {
        if (previous.resetKey !== this.props.resetKey && this.state.failed) this.setState({ failed: false })
    }
    render() {
        if (!this.state.failed) return this.props.children
        return (
            <section className="page-error" role="alert">
                <span className="empty-symbol">
                    <AlertCircle size={25} />
                </span>
                <h1>This page couldn’t be displayed</h1>
                <p>
                    Reload to fetch the latest version. If you were saving or posting, check the record’s
                    status before trying again.
                </p>
                <button className="btn btn-primary" onClick={() => window.location.reload()}>
                    <RefreshCw size={15} />
                    Reload page
                </button>
                <a className="btn btn-ghost" href={appPath('/dashboard')}>
                    Return to Home
                </a>
            </section>
        )
    }
}
PageErrorBoundary.propTypes = { children: PropTypes.node, resetKey: PropTypes.string }
