import { Navigate } from 'react-router-dom'
import { useWorkspace } from '@/Workspace'

export default function AdminRoute({ children }) {
  const { user } = useWorkspace()
  return user.role === 'admin' ? children : <Navigate to="/" replace />
}
