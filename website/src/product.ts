export const repository = 'https://github.com/AmitabhDey-byte/Faultline';
export const releases = `${repository}/releases/latest`;
export const coffee = 'https://buymeacoffee.com/amitabh_dey';
export const npmPackage = 'https://www.npmjs.com/package/faultline-terminal';

export const installOptions = [
  {
    id: 'windows',
    label: 'Windows',
    shell: 'PowerShell',
    summary: 'Windows x64 · Node.js 18+',
    command: 'npm.cmd install --global faultline-terminal\nfaultline',
    detail: 'The npm package bundles the Faultline executable. Launch it in your terminal to open the interactive workspace.',
  },
  {
    id: 'linux',
    label: 'Debian / Ubuntu',
    shell: 'Bash',
    summary: 'Debian / Ubuntu x64 · signed APT repository',
    command: [
      'base=https://amitabhdey-byte.github.io/Faultline/apt',
      'key="$(mktemp)" &&',
      'curl -fsSL "$base/faultline-archive-keyring.asc" -o "$key" &&',
      'sudo install -D -m 0644 "$key" /etc/apt/keyrings/faultline-archive-keyring.asc &&',
      'rm -f "$key" &&',
      'printf \'%s\\n\' \'Types: deb\' "URIs: $base/" \'Suites: ./\' \'Architectures: amd64\' \\',
      '  \'Signed-By: /etc/apt/keyrings/faultline-archive-keyring.asc\' |',
      '  sudo tee /etc/apt/sources.list.d/faultline.sources >/dev/null &&',
      'sudo apt update &&',
      'sudo apt install faultline',
    ].join('\n'),
    detail: 'Set up the signed repository once, then run faultline. GitHub Releases also offers standalone Linux x64 downloads.',
  },
  {
    id: 'source',
    label: 'From source',
    shell: 'Shell',
    summary: 'Python 3.11+ · pipx',
    command: 'git clone https://github.com/AmitabhDey-byte/Faultline.git\ncd Faultline\npipx install .\nfaultline',
    detail: 'Install from the repository with pipx to give Faultline its own Python environment.',
  },
] as const;

export const capabilities = [
  {
    icon: 'diagnostic',
    title: 'Intelligent diagnosis',
    body: 'Paste an error or wrap a command to get a probable cause, a confidence rating, and a suggested next step.',
    snippet: 'faultline run -- python train.py',
  },
  {
    icon: 'terminal',
    title: 'Shell-aware debugging',
    body: 'Get an explanation prompt in Bash or Zsh when a command fails. Faultline can use individual pipeline exit statuses to pinpoint a failed stage.',
    snippet: 'faultline shell --shell zsh',
  },
  {
    icon: 'history',
    title: 'Local Error Memory',
    body: 'Recall relevant diagnoses and verified fix outcomes from a local SQLite database. Clear the history at any time.',
    snippet: 'faultline history --limit 5',
  },
] as const;
