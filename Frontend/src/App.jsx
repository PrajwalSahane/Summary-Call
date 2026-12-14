import { Suspense, lazy } from 'react'
import { MotionConfig } from 'framer-motion'
import PageErrorBoundary from './components/PageErrorBoundary'
import { BrowserRouter, Routes, Route, Navigate, Outlet } from 'react-router-dom'
import { clientConfig } from './config.js'
import { ToastProvider } from './Toast'
import { ThemeProvider } from './ThemeContext'
import { TallyProvider } from './TallyContext'
import Layout from './Layout'
const AccountRecovery = lazy(() => import('./pages/AccountRecovery'))
const Login = lazy(() => import('./pages/Login'))
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Statements = lazy(() => import('./pages/Statements'))
const Review = lazy(() => import('./pages/Review'))
const Settings = lazy(() => import('./pages/Settings'))
const Billing = lazy(() => import('./pages/Billing'))
const UserManagement = lazy(() => import('./pages/UserManagement'))
const MasterEditor = lazy(() => import('./pages/MasterEditor'))
const TallyMasters = lazy(() => import('./pages/TallyMasters'))
import './index.css'

function RequireAuth() {
    return localStorage.getItem('pvs_token') ? <TallyProvider key={localStorage.getItem('pvs_user')}><Outlet /></TallyProvider> : <Navigate to="/login" replace />
}

function RequireAdmin() {
    const user = (() => {
        try {
            return JSON.parse(localStorage.getItem('pvs_user'))
        } catch {
            return null
        }
    })()
    if (!localStorage.getItem('pvs_token')) return <Navigate to="/login" replace />
    if (user?.role !== 'admin') return <Navigate to="/dashboard" replace />
    return <Outlet />
}

function PageLoader() {
    return (
        <div className="page-loader" role="status" aria-label="Loading page">
            <span className="spinner spinner-lg" />
        </div>
    )
}

export default function App() {
    return (
        <MotionConfig reducedMotion="user">
            <ThemeProvider>
                <ToastProvider>
                        <PageErrorBoundary>
                            <BrowserRouter basename={clientConfig.basePath || undefined}>
                                <Suspense fallback={<PageLoader />}>
                                    <Routes>
                                        <Route path="/login" element={<Login />} />
                                        <Route path="/account" element={<AccountRecovery />} />
                                        <Route element={<RequireAuth />}>
                                            <Route
                                                element={
                                                    <Layout>
                                                        <Suspense fallback={<PageLoader />}>
                                                            <Outlet />
                                                        </Suspense>
                                                    </Layout>
                                                }
                                            >
                                                <Route index element={<Navigate to="/dashboard" replace />} />
                                                <Route path="/dashboard" element={<Dashboard />} />
                                                <Route path="/statements" element={<Statements />} />
                                                <Route path="/review/:id" element={<Review />} />
                                                <Route path="/tally/manage" element={<MasterEditor />} />
                                                <Route path="/tally" element={<TallyMasters />} />
                                                <Route path="/tally/:tab" element={<TallyMasters />} />
                                                <Route path="/settings" element={<Settings />} />
                                                <Route path="/billing" element={<Billing />} />
                                                <Route element={<RequireAdmin />}>
                                                    <Route path="/users" element={<UserManagement />} />
                                                </Route>
                                            </Route>
                                        </Route>
                                        <Route
                                            path="/upload"
                                            element={<Navigate to="/statements" replace />}
                                        />
                                        <Route path="*" element={<Navigate to="/dashboard" replace />} />
                                    </Routes>
                                </Suspense>
                            </BrowserRouter>
                        </PageErrorBoundary>
                </ToastProvider>
            </ThemeProvider>
        </MotionConfig>
    )
}
