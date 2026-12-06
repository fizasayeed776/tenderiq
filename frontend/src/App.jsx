import { Navigate, Route, Routes } from "react-router-dom";
import { useAuth } from "./auth";
import { Spinner } from "./components/ui";
import Layout from "./components/Layout";
import Login from "./pages/Login";
import Dashboard from "./pages/Dashboard";
import Rfps from "./pages/Rfps";
import RfpDetail from "./pages/RfpDetail";
import Library from "./pages/Library";
import ProposalRoom from "./pages/ProposalRoom";
import Profile from "./pages/Profile";

function Protected({ children }) {
  const { user, loading } = useAuth();
  if (loading) return <div className="center-screen"><Spinner size={28} /></div>;
  return user ? children : <Navigate to="/login" replace />;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Protected><Layout /></Protected>}>
        <Route index element={<Dashboard />} />
        <Route path="rfps" element={<Rfps />} />
        <Route path="rfps/:id" element={<RfpDetail />} />
        <Route path="library" element={<Library />} />
        <Route path="proposals/:id" element={<ProposalRoom />} />
        <Route path="profile" element={<Profile />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
