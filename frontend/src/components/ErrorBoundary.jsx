import { Component } from "react";

export default class ErrorBoundary extends Component {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  render() {
    if (this.state.hasError) {
      return (
        <main className="fatal-error">
          <section className="card pad">
            <h1>Something went wrong</h1>
            <p className="muted">TenderIQ couldn't display this page. Reload the page to try again.</p>
            <button className="btn primary" onClick={() => window.location.reload()}>Reload the page</button>
          </section>
        </main>
      );
    }
    return this.props.children;
  }
}
