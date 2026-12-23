import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { useUser } from "./lib/auth";
import { Logo } from "./components/Icon";
import Layout from "./components/Layout";
import Login from "./pages/Login";
import Dashboard from "./pages/Dashboard";
import Chat from "./pages/Chat";
import Campaigns from "./pages/Campaigns";
import Leads from "./pages/Leads";
import Portfolio from "./pages/Portfolio";
import Voice from "./pages/Voice";
import BookingEngine from "./booking/BookingEngine";
import PublicBooking from "./booking/PublicBooking";
import Settings from "./pages/Settings";
import TradingLab from "./tradinglab/TradingLab";

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<SignedOut><Login /></SignedOut>} />
      {/* customers: book a car with Sophie, no login */}
      <Route path="/book" element={<PublicBooking />} />
      <Route element={<SignedIn><Layout /></SignedIn>}>
        <Route path="/dashboard" element={<Dashboard />} />
        <Route path="/chat" element={<Chat />} />
        <Route path="/campaigns" element={<Campaigns />} />
        <Route path="/leads" element={<Leads />} />
        <Route path="/portfolio" element={<Portfolio />} />
        <Route path="/booking-engine" element={<BookingEngine />} />
        <Route path="/voice" element={<Voice />} />
        <Route path="/settings" element={<Settings />} />
        <Route path="/trading-lab" element={<TradingLab />} />
      </Route>
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}

/** Pages that need a signed-in admin; everyone else goes to /login. */
function SignedIn({ children }: { children: ReactNode }) {
  const user = useUser();
  if (user === undefined) return <Splash />;
  return user ? children : <Navigate to="/login" replace />;
}

/** The login page; once signed in, go straight to the dashboard. */
function SignedOut({ children }: { children: ReactNode }) {
  const user = useUser();
  if (user === undefined) return <Splash />;
  return user ? <Navigate to="/dashboard" replace /> : children;
}

function Splash() {
  return (
    <div className="splash" aria-label="Loading">
      <Logo size={48} />
    </div>
  );
}
