if vim.loader then
  vim.loader.enable()
end
vim.g.maplocalleader = "\\"
-- bootstrap lazy.nvim, LazyVim and your plugins
require("config.lazy")
