<div align="center">

# LucimaTools · Lucima's Deep Phantom

<img src="./assets/app-icon.png" width="200" alt="LucimaTools">

✨ Native, lightweight, cross-platform ✨

[简体中文](README.md) | English

![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg?style=flat-square&logo=python&logoColor=white)
![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4.svg?style=flat-square&logo=windows11&logoColor=white)
![Android](https://img.shields.io/badge/Android-7.0%2B-3DDC84.svg?style=flat-square&logo=android&logoColor=white)
![iOS](https://img.shields.io/badge/iOS-15%2B-222222.svg?style=flat-square&logo=apple&logoColor=white)
[![License: GPL v3](https://img.shields.io/badge/License-GPL%20v3-blue.svg?style=flat-square)](LICENSE)
[![QQ Group](https://img.shields.io/badge/QQ%20Group-1032070842-5865F2.svg?style=flat-square)](https://qm.qq.com/q/YsvXane7Wq)
[![Discord](https://img.shields.io/badge/Discord-NnTce6zvKY-5865F2.svg?style=flat-square&logo=discord&logoColor=white)](https://discord.com/invite/NnTce6zvKY)

</div>

## About

LucimaTools is an open-source project built to reduce the daily grind for *Ark Re:Code* players. It uses the game's lower-level interactions to provide a headless framework that can execute tasks without running the game client. On either supported platform, LucimaTools offers ready-to-use automation so you can spend less time on repetitive chores and more time on team building, chatting with the community, or being with the people who matter.

## Features

**Automated tasks**

- Daily check-in
- Base rewards (power conversion / growth potions / star-up crystals / skill modules)
- Dispatch missions
- Daily/weekly achievement rewards
- Free Secret Shop refreshes
- Daily free recruitment
- Virtual Illusion
- Arena NPC battles
- Redeem codes
- Guild check-in, donations, aid, weekly quests, and shop purchases

**Manual tasks**

- Claim all mail
- Secret Shop refreshes using diamonds
- Hunt / element / event stages
- Fictional Abyss
- Store purchases

**Other features**

- Equipment filter
- Encyclopedia

> More features are in development.

## Quick Start

Download the [release for your platform](https://github.com/StardustChocolate/lucima-tools/releases).
On ARM64 devices running iOS 15 or later, sign the IPA and all embedded frameworks before installing.
Keep the same signing identity and bundle ID for upgrades. The optional quiet surf loop in background
settings is off by default. It can increase battery use, and iOS may still suspend the app.

Your password is used only to obtain a login token and is never stored on disk. The token is
protected by Windows DPAPI, Android Keystore, or iOS Keychain.

### Developer Build

Install Python 3.12, then run these commands from the project root on Windows to install dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**Local development**: Run `.\start.bat` and open <http://127.0.0.1:27843> in your browser.
Alternatively, run `python -m desktop.run` to launch the desktop window (requires Edge / WebView2).

Windows packaging requires PyInstaller. Android builds require JDK 17 and the Android SDK (API 34).
Building the iOS app on Windows x64 requires Pillow. The first build downloads and verifies the compiler and Python runtime.

```powershell
python -m pip install pyinstaller==6.20.0  # Windows packaging only
python -m pip install Pillow==12.2.0      # iOS packaging
.\build-debug.bat win                     # Windows ZIP
.\build-debug.bat android                 # Android APK
.\build-debug.bat ios                     # Unsigned iOS IPA
.\build-debug.bat all                     # All three platforms (default)
```

Test packages are saved to `debug/<version>/` and do not connect to the production update service.
Release builds use `build.bat`, require local update settings and release signing, and are saved to `releases/<version>/`.
See the [build guide](BUILD.md) for environment setup, signing, and resource synchronization.

## License

LucimaTools source code is released under the [GNU General Public License v3.0](LICENSE).
In-game artwork, character portraits, equipment icons, and other third-party resources in this repository are not licensed under the GPL; their copyrights remain with their respective authors and rights holders.

## Notice

- This project is provided solely for **learning, research, and reference**. It does not constitute formal advice, representation, or warranty of any kind.
- This software is provided **as is**, without any express or implied warranty, including warranties of merchantability, fitness for a particular purpose, and non-infringement. The authors and copyright holders are not responsible for results arising from use or other handling of the software.
- Under no circumstances shall the authors or contributors be liable for claims, damages, or other liability arising from use of, or inability to use, this software, whether in contract, tort, or otherwise, even if advised of the possibility of such damage.
- Links to third-party websites, resources, or code are provided for reference only. The authors do not warrant their accuracy, legality, or security.
- Users are responsible for ensuring that their use complies with the laws and regulations of their country or region. Any legal risk arising from use is borne by the user.
- If this project unintentionally infringes the rights of any person or entity, contact us through an Issue or by email. We will investigate and take appropriate action, including removal where necessary.
