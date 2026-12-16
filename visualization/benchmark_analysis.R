# benchmark analysis

# Lucas Watson

# load libraries ----------------------------------------------------------

library(tidyverse)
library(here)

# helper util -------------------------------------------------------------

# nice plot theme
fp_theme <- function() {
  theme_bw() + 
    theme(
      text = element_text(family = 'Aptos', size = 14),
      title = element_text(family = 'Aptos', face = 'bold', size = 16),
      panel.grid.major.x = element_blank(),
      panel.grid.minor = element_blank(), 
      strip.background = element_rect(color = 'black', fill = 'black'), 
      strip.text = element_text(color = 'white', face = 'bold')
    )
}

library(showtext)

font_add('Aptos', regular = 'Aptos.ttf', bold = 'Aptos-bold.ttf')

showtext_opts(dpi = 300)
showtext_auto()

# load data ---------------------------------------------------------------

benchmarks <- read_csv(here('model_output', 'benchmarks.csv'))

glimpse(benchmarks)

# make key variables into factors
benchmarks <- benchmarks |> 
  mutate(
    across(model:effort, factor)
  ) |> 
  mutate(
    log_workers = log(workers), 
    wall_time_labeled = str_c(round(wall_clock_s), 's')
  )

# visualization -----------------------------------------------------------

benchmarks |> 
  group_by(n_transcripts, effort, workers) |> 
  summarize(
    clock_time = mean(wall_clock_s)
  )

# visualize the wall time speedups with more workers across range of input sizes
benchmarks |> 
  group_by(n_transcripts, effort, log_workers) |> 
  summarize(
    wall_clock_s = mean(wall_clock_s), 
    workers = unique(workers)
  ) |> 
  filter(n_transcripts == 40) |> 
  ggplot(aes(x = log_workers, y = wall_clock_s)) +
  
  # line
  geom_line(
    aes(color = effort), 
    linewidth = 1.5
  ) +
  
  # labels
  labs(
    x = 'Number of workers', 
    y = 'Wall time (s)'
  ) + 
  
  # scales
  scale_x_continuous(
    breaks = unique(benchmarks$log_workers), 
    labels = unique(benchmarks$workers)
  ) + 
  scale_color_manual(
    'Model', 
    labels = c('Low effort GPT-5.0', 'Default GPT-5.0'), 
    values = c('#C41E3A', '#004687')
  ) +
  
  # theme
  fp_theme()

# save
ggsave(
  here('fig_output', 'wall_time_comp_by_model.png'), device = 'png', 
  width = 8, height = 6, units = 'in', dpi = 300
)

# only actually had data from full worker array set with 40 responses scored, 
# will be enough for us, b/c full thing takes a long time for LB to run