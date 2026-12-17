import { Component, type ErrorInfo, type ReactNode } from "react";

export interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

/** Single top-level error boundary preventing unhandled render failures. */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      message: error.message || "Unexpected rendering error",
    };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("Dashboard render error:", error.message, info.componentStack);
  }

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div
          role="alert"
          className="m-6 rounded-lg border border-red-300 bg-red-50 p-6 text-red-900"
        >
          <h1 className="text-lg font-semibold">Dashboard Error</h1>
          <p className="mt-2 text-sm">{this.state.message}</p>
        </div>
      );
    }
    return this.props.children;
  }
}
