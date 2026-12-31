class Extra < Formula
  include Language::Python::Virtualenv

  desc "Flashless Linux, Windows & macOS Computer-Use Engine & MCP Server"
  homepage "https://extra.yantraos.com"
  url "https://github.com/AIYantra/extra/archive/refs/tags/v0.4.8.tar.gz"
  sha256 "0c5698b4e156c4a8324941362ad1550dc052237d51ae59d38ba6a3b4a0b1d4c4"
  license "MIT"

  depends_on "python@3.12"
  depends_on :macos => :monterey

  def install
    virtualenv_install_with_resources
    bin.install_symlink libexec/"bin/extra" => "extra"
  end

  def post_install
    system bin/"extra", "doctor"
  end

  test do
    assert_match "extra 0.4.8", shell_output("#{bin}/extra --version")
  end
end
