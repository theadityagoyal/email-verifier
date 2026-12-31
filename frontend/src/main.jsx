import React, { lazy, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import toast, { Toaster, useToasterStore } from 'react-hot-toast'
import RouteFallback from './components/ui/RouteFallback'
import { BrowserRouter } from 'react-router-dom'
import './index.css'

import Workspace from './Workspace'

// Signed-out users only need the authentication screens. Warm the shell
// alongside session restoration for returning users.
const loadApp = () => import('./App')
const App = lazy(loadApp)
if (sessionStorage.getItem('workspaceToken')) {
  loadApp().catch(error => console.warn('Workspace preload failed', error.name))
}

function NotificationToasts() {
  const { toasts } = useToasterStore()
  React.useEffect(() => {
    const visible = toasts.filter(t => t.visible && t.id.startsWith('notification-toast-'))
    if (!visible.length) return
    const dismiss = () => visible.forEach(t => toast.dismiss(t.id))
    document.addEventListener('click', dismiss, true)
    return () => document.removeEventListener('click', dismiss, true)
  }, [toasts])
  return <Toaster position="bottom-right" />
}

function bootstrap() {
  createRoot(document.getElementById('root')).render(
    <React.StrictMode>
      <BrowserRouter>
        <ErrorBoundary>
          <Workspace>
            <Suspense fallback={<RouteFallback />}>
              <App />
            </Suspense>
            {/* React Query Devtools - only in development */}
            {process.env.NODE_ENV === 'development' && (
              <Suspense fallback={null}>
                <ReactQueryDevtools initialIsOpen={false} />
              </Suspense>
            )}
          </Workspace>
          <NotificationToasts />
        </ErrorBoundary>
      </BrowserRouter>
    </React.StrictMode>
  )
}

// Error boundary component for graceful error handling
class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props)
    this.state = { hasError: false }
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, name: error?.name || "Error" }
  }

  componentDidCatch(error, errorInfo) {
    // Log error to monitoring service in production
    console.error('Render failed', error?.name, errorInfo.componentStack)
  }

  render() {
    if (this.state.hasError) {
      // Fallback UI when error occurs
      return (
        <div className="min-h-screen flex items-center justify-center bg-[var(--background)] text-[var(--foreground)] p-6">
          <div className="text-center bg-[var(--card)] rounded-xl p-8 shadow-lg max-w-2xl w-full">
            <h2 className="text-2xl font-bold text-[var(--error)] mb-4">
              Something went wrong
            </h2>
            <div className="text-[var(--foreground-secondary)] mb-6">
              We're sorry, but an unexpected error occurred. Please try refreshing the page.
              {process.env.NODE_ENV === 'development' && (
                <div className="mt-4 p-4 bg-[color:color-mix(in_srgb,var(--muted)_50%,transparent)] rounded-lg text-sm">
                  <code className="bg-[color:color-mix(in_srgb,var(--card)_50%,transparent)] px-2 py-1 rounded">
                    {this.state.name}
                  </code>
                </div>
              )}
            </div>
            <button
              onClick={() => window.location.reload()}
              className="btn-primary hover:bg-[var(--accent-hover)]"
            >
              Refresh Page
            </button>
          </div>
        </div>
      )
    }

    return this.props.children
  }
}

// Dynamically import React Query Devtools only in development
const ReactQueryDevtools = process.env.NODE_ENV === 'development'
  ? lazy(() => import('@tanstack/react-query-devtools').then(mod => ({
      default: mod.ReactQueryDevtools
    })))
  : null

bootstrap()
