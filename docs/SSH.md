# Reaching a lab PC through SSH

Normally a client talks to each module on its own pair of ports. Where the
network lets only SSH (TCP port 22) through to the lab PC, or you want to watch
a scan on a phone, one SSH connection is enough:

- **Mission Control on another PC** sends everything -- cards, GUIs, the
  measurement suite -- through that one connection. Nothing else changes:
  same addresses, same encryption keys, same control rules.
- **A browser** (phone, or a PC without AaltoFlow) opens the **web view**: the
  running scan with its live map, and the buttons Pause, Abort and Stop queue.

Logging in is by SSH key only. Mission Control never asks for a password.

## 1. On the lab PC, once (administrator)

Open PowerShell **as administrator**.

Install and start Windows' own SSH server:

```powershell
Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
```

```powershell
Set-Service sshd -StartupType Automatic; Start-Service sshd
```

Let only your own network reach it (put in the addresses your office PCs have;
`-Profile Any` because Windows often files a lab network under "Public"):

```powershell
Set-NetFirewallRule -Name OpenSSH-Server-In-TCP -Profile Any -RemoteAddress <your network, e.g. 10.0.0.0/24>
```

Show the PC's fingerprint and keep it: you compare it at the first login.

```powershell
ssh-keygen -lf C:\ProgramData\ssh\ssh_host_ed25519_key.pub
```

### Put the other PC's public key on it

On the office PC, Mission Control > **SSH...** > *Copy this PC's public key*
(or the file `C:\Users\<you>\.ssh\id_ed25519.pub`; if there is none yet, run
`ssh-keygen -t ed25519` there). It is one line, and not a secret. Where it goes
on the lab PC depends on the lab user:

- an **ordinary** user: a line in `C:\Users\<lab user>\.ssh\authorized_keys`;
- an **administrator**: a line in
  `C:\ProgramData\ssh\administrators_authorized_keys`. Windows ignores that
  file unless only administrators can change it:

```powershell
icacls C:\ProgramData\ssh\administrators_authorized_keys /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F"
```

The file must have no `.txt` ending (Notepad likes to add one).

### Switch password logins off

Do this after the key works, or you lock yourself out. In
`C:\ProgramData\ssh\sshd_config` (Notepad as administrator), set this line
**above** the first `Match` line:

```
PasswordAuthentication no
```

then

```powershell
Restart-Service sshd
```

Whoever has a key on this list can use the PC as that user: keep the list short
and delete the line of a PC that leaves the lab.

## 2. On the office PC: Mission Control > SSH...

1. Enter the lab PC **exactly as its remote cards have it** (the same name or
   the same address), the Windows user there, and *Save*.
2. *Log in once by hand...* opens a console. Compare the fingerprint with the
   one from step 1, answer `yes`; when you are in, type `exit`.
3. *Try again now*. The state becomes **connected**, and the PC's cards say
   *through SSH: connected*.

From then on Mission Control opens the connection when it starts, opens it
again when it drops, and closes it when it closes. GUIs, the suite and scripts
started on this PC use it by themselves, as long as Mission Control is open. A
window that was already open keeps its old way until it is opened again.

*Remove* goes back to the direct way. The list is per PC
(`ssh_routes.json`, next to this PC's encryption key), and a PC that is not on
it is reached directly, as always.

| It says | Do this |
|---|---|
| log in once by hand first | step 2 |
| refused the login | the public key is not (or not in the right file) on the lab PC, for this user |
| no answer on the SSH port | PC off, no SSH server, or the network / firewall blocks port 22 |
| fingerprint is not the one accepted before | find out why before going on: the PC was reinstalled, or another PC has its address |

A private key **with a passphrase** works only through Windows' `ssh-agent`
service, since nobody is there to type it.

## 3. The web view

On the **lab PC**, Mission Control > card **Web view** > *Start*. Tick *start by
itself* to have it whenever Mission Control runs there.

- **From a PC with Mission Control:** SSH... > *Open web page*.
- **From another PC:** run this, leave it open, and open
  <http://localhost:8650>:

```powershell
ssh -N -L 8650:localhost:8650 <lab user>@<lab PC>
```

- **From a phone:** any SSH app with *local port forwarding* (local port 8650
  to `localhost` port 8650), then the browser at `http://localhost:8650`. The
  phone needs a key of its own on the lab PC's list, and it must be on a network
  that reaches the lab PC, so usually the university's VPN.

The page shows the scan, how far it is, the live map or curve, the queue and
the log. *Pause*, *Abort* and *Stop queue* always work, whoever holds control.
*Resume* and the answer to a waiting scan are refused while another PC holds
control. Defining or starting scans and moving instruments are not possible
from the page.

It listens on the lab PC itself only, never on the network: who can open it is
exactly who can log in through SSH. The scan server's log says "web view
(<PC>)", not which person pressed.
