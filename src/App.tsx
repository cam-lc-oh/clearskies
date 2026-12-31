import { Toaster } from "@/components/ui/toaster";
import { Toaster as Sonner } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { PersistQueryClientProvider } from "@tanstack/react-query-persist-client";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { lazy, Suspense, useEffect } from "react";
import ScrollToTop from "./components/ScrollToTop";
import { queryClient, persister, PERSIST_MAX_AGE } from "./lib/queryClient";

// Each page loads on demand, so the Google Sites embed only downloads the
// map instead of every page's charts and animations.
const pages = {
  Index: () => import("./pages/Index"),
  Dashboard: () => import("./pages/Dashboard"),
  Map: () => import("./pages/Map"),
  EmbedMap: () => import("./pages/EmbedMap"),
  LearnPage: () => import("./pages/LearnPage"),
  Contact: () => import("./pages/Contact"),
  NotFound: () => import("./pages/NotFound"),
  AboutPage: () => import("./pages/AboutPage"),
  NetworkHealth: () => import("./pages/NetworkHealth"),
};
const Index = lazy(pages.Index);
const Dashboard = lazy(pages.Dashboard);
const Map = lazy(pages.Map);
const EmbedMap = lazy(pages.EmbedMap);
const LearnPage = lazy(pages.LearnPage);
const Contact = lazy(pages.Contact);
const NotFound = lazy(pages.NotFound);
const AboutPage = lazy(pages.AboutPage);
const NetworkHealth = lazy(pages.NetworkHealth);

// After the first page is up, quietly download the rest so moving between
// pages is instant. Skipped inside the embed, which only ever shows the map.
const usePreloadPages = () => {
  useEffect(() => {
    if (window.location.pathname.startsWith("/embed")) return;
    const load = () => Object.values(pages).forEach((p) => p().catch(() => {}));
    const idle = (window as any).requestIdleCallback;
    const handle = idle ? idle(load, { timeout: 3000 }) : window.setTimeout(load, 1500);
    return () => {
      if (idle) (window as any).cancelIdleCallback?.(handle);
      else window.clearTimeout(handle);
    };
  }, []);
};

const App = () => {
  usePreloadPages();

  return (
    <PersistQueryClientProvider
      client={queryClient}
      persistOptions={{ persister, maxAge: PERSIST_MAX_AGE, buster: "v1" }}
    >
      <TooltipProvider>
        <Toaster />
        <Sonner position="top-right" closeButton richColors />
        <BrowserRouter>
          <ScrollToTop />
          <Suspense fallback={null}>
            <Routes>
              <Route path="/" element={<Index />} />
              <Route path="/dashboard" element={<Dashboard />} />
              <Route path="/map" element={<Map />} />
              <Route path="/embed/map" element={<EmbedMap />} />
              <Route path="/learn" element={<LearnPage />} />
              <Route path="/contact" element={<Contact />} />
              <Route path="/about" element={<AboutPage />} />
              <Route path="/network" element={<NetworkHealth />} />
              <Route path="*" element={<NotFound />} />
            </Routes>
          </Suspense>
        </BrowserRouter>
      </TooltipProvider>
    </PersistQueryClientProvider>
  );
};

export default App;
