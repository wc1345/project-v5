import { Navigate, Route, Routes } from 'react-router-dom'
import { AuthProvider } from './auth/AuthContext'
import { DemoAccountProvider } from './auth/DemoAccountContext'
import { RequireAuth } from './auth/RequireAuth'
import { LoginPage } from './pages/LoginPage'
import { ChatPage } from './pages/ChatPage'
import { GraphPage } from './pages/GraphPage'
import { ApprovalCenterPage } from './pages/ApprovalCenterPage'

export default function App() {
  return (
    <AuthProvider>
      <DemoAccountProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route
            path="/chat"
            element={
              <RequireAuth>
                <ChatPage />
              </RequireAuth>
            }
          />
          <Route
            path="/approvals"
            element={
              <RequireAuth>
                <ApprovalCenterPage />
              </RequireAuth>
            }
          />
          <Route
            path="/graph"
            element={
              <RequireAuth>
                <GraphPage />
              </RequireAuth>
            }
          />
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
      </DemoAccountProvider>
    </AuthProvider>
  )
}
