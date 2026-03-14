<div align="center">
  <img src="assets/banner.png" alt="OMNI-IDE Banner" width="800">

  # OMNI-IDE
  ### *The Self-Healing AI-Powered IDE for Futuristic Coding*

  [![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
  [![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
  [![Version](https://img.shields.io/badge/version-2.0.0-orange.svg)](https://github.com/omni-ide)
  [![UI Framework](https://img.shields.io/badge/UI-PyQt6-blueviolet.svg)](https://www.riverbankcomputing.com/software/pyqt/)

  ---

  [Features](#-key-features) • [Installation](#-getting-started) • [Shortcuts](#-keyboard-shortcuts) • [Architecture](#-system-architecture) • [Roadmap](#-future-roadmap)
</div>

## 🌟 Overview

**OMNI-IDE** is not just another text editor. It is a professional-grade, AI-integrated development environment built on top of **PyQt6** and **QScintilla**, designed from the ground up to leverage the world's most powerful LLMs. With its unique **Dual-Tier AI architecture**, OMNI-IDE handles model rotation and rate-limiting gracefully, ensuring you never lose your flow.

## 🚀 Key Features

- **🧠 Intelligent Brain Engine**: Rotating model system (53+ models) with automatic failover and smart context management.
- **⚡ AI Agent Orchestration**: OMNI can autonomously create files, folders, and delete items. Apply complex project changes with a single click.
- **📁 Enhanced File Explorer**: Professional file management with right-click context menus for creating/deleting items and keyboard shortcut support.
- **⚡ Self-Healing Bootstrap**: A dedicated laundry-list of dependencies? Gone. The bootstrapper handles everything.
- **🎨 Visual Excellence**: High-fidelity, color-coded file icons and a sleek, modern dark-themed UI.
- **💾 Shadow Sync Persistence**: Real-time chat history persistence with modular restoration and deletion.
- **🛠 Integrated Terminal**: A high-performance terminal with AI diagnostics for error logs.
- **🧩 Smart Snippets**: Selection-aware AI chat and inline suggestions (Ghost Text style).

## 🛠 Getting Started

### Prerequisites

- **Python 3.10 or higher**
- A valid API Key (LiteLLM support for Anthropic, OpenAI, Gemini, etc.)

### Installation

1. **Clone the repository**:
   ```bash
   git clone https://github.com/your-repo/omni-ide.git
   cd omni-ide
   ```

2. **Configure Environment**:
   Create a `.env` file in the root directory:
   ```env
   LITELLM_API_KEY=your_key_here
   ```

3. **Launch**:
   ```bash
   python launch.py
   ```
   *The IDE will automatically verify and install all necessary dependencies on first launch.*

## ⌨ Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl + L` | **Explain Selection** / Global Chat |
| `Ctrl + I` | **Inline AI Suggestion** |
| `Ctrl + Shift + O` | **Open Project Folder** |
| `Ctrl + B` | **Build & Run Project** |
| `F5` | **Run Current File** |
| `Ctrl + Shift + E` | **Toggle File Explorer** |
| `Ctrl + Shift + A` | **Toggle AI Panel** |

## 📐 System Architecture

OMNI-IDE is built with modularity in mind:

- **`launch.py`**: The entry handler. Manages dependencies and the launch-time splash screen.
- **`brain/`**: The core AI logic. Handles model rotation, prompt engineering, and LLM communication via LiteLLM.
- **`ui/`**: Custom PyQt6 widgets including the `OMNIEditor`, `TerminalWidget`, and `AI_Panel`.
- **`core/`**: System-wide configuration and central state management.

## 🗺 Future Roadmap

- [ ] **Plugin System**: Support for community-driven extensions.
- [ ] **Remote Development**: SSH integration for cloud-based coding.
- [ ] **Collaborative Coding**: Real-time "Share & Pair" sessions with AI support.
- [ ] **Extended Language Support**: Enhanced LSP integration for 20+ languages.

## 📄 License

Distributed under the MIT License. See `LICENSE` for more information.

---

<p align="center">
  Built with ❤️ by the OMNI-IDE Team
</p>
