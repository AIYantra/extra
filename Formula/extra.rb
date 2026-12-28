class Extra < Formula
  include Language::Python::Virtualenv

  desc "Flashless Linux, Windows & macOS Computer-Use Engine & MCP Server"
  homepage "https://extra.yantraos.com"
  url "https://github.com/AIYantra/extra/archive/refs/tags/v0.4.7.tar.gz"
  sha256 "8ef750f62ad4d4819cca9cf4e5b1619341d9f77095196d1d6c46f970f304a497"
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
    assert_match "extra 0.4.7", shell_output("#{bin}/extra --version")
  end
end
