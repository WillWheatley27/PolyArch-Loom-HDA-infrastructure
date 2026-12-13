# The Critic's synthesis: Design Compiler, SAED14 RVT tt0p8v25c, the mult study's flow
# (Decomposable_FU mult/synth/syn_mult.tcl, one_ghz corner), for any block.
#   RTL      space-separated absolute paths of the design's files
#   TOP      the top module
#   OUT      where the reports, netlist, SDF and SDC go
#   PERIOD   the target clock period in ns
#   CLOCKED  1 for a block with a clock: every path (input to register, register to register,
#            register to output, input to output) must fit in PERIOD; 0 for a combinational block:
#            every input to output path must (set_max_delay, as the study did)
# Run with a fresh copy of the alib-52 cache in the work directory, one design per dc_shell session,
# so that no result depends on an earlier compile.
set LIB_DIR /mnt/nas0/eda.libs/saed14/EDK_03_2025/SAED14nm_EDK_STD_RVT/liberty/nldm/base
set LIB saed14rvt_base_tt0p8v25c.db
set search_path [concat $search_path $LIB_DIR]
set link_library [list * $LIB]
set target_library [list $LIB]
set_app_var hdlin_sverilog_std 2017

set top $::env(TOP)
set period $::env(PERIOD)
set out $::env(OUT)

if {[analyze -format sverilog $::env(RTL)] == 0} { error "analyze failed" }
elaborate $top
if {[link] == 0} { error "link failed: unresolved references in $top" }
if {$::env(CLOCKED)} {
  create_clock -name clk -period $period [get_ports clk]
  set data [remove_from_collection [all_inputs] [get_ports clk]]
  set_input_delay 0 -clock clk $data
  set_output_delay 0 -clock clk [all_outputs]
} else {
  set_max_delay $period -from [all_inputs] -to [all_outputs]
}
compile_ultra -area_high_effort_script -no_autoungroup
catch {set_switching_activity -static_probability 0.5 -toggle_rate 0.2 -period 1.0 [all_inputs]}

set arrival 0.0
foreach_in_collection p [get_timing_paths -delay_type max -max_paths 1 -nworst 1] {
  set arrival [get_attribute $p arrival]
}

file mkdir $out
report_area > ${out}/report_area.rpt
report_power -analysis_effort low > ${out}/report_power.rpt
report_timing -delay_type max -nworst 1 -input_pins > ${out}/report_timing.rpt
report_reference > ${out}/report_reference.rpt
change_names -rules verilog -hierarchy
write -format verilog -hierarchy -output ${out}/netlist.v
write_sdf ${out}/netlist.sdf
write_sdc ${out}/netlist.sdc
set fh [open ${out}/result.txt w]
puts $fh "TOP=${top} PERIOD_NS=${period} CLOCKED=$::env(CLOCKED) ARRIVAL_NS=${arrival} LIBRARY=${LIB}"
close $fh
quit
