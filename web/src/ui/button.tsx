import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";

const styles = cva(
  "inline-flex items-center justify-center gap-2 rounded-md font-semibold transition-colors disabled:opacity-50 disabled:cursor-not-allowed",
  {
    variants: {
      variant: {
        default: "bg-accent text-white hover:bg-[#133d79] px-5 min-h-12",
        outline: "bg-white border border-line hover:bg-[#f0f6ff] px-4 min-h-11",
        ghost: "text-accent hover:bg-[#e5f1ff] px-2 min-h-10",
      },
    },
    defaultVariants: { variant: "default" },
  },
);

export function Button({
  className,
  variant,
  asChild = false,
  ...props
}: React.ComponentProps<"button"> & VariantProps<typeof styles> & { asChild?: boolean }) {
  const Component = asChild ? Slot : "button";
  return (
    <Component data-slot="button" className={twMerge(clsx(styles({ variant }), className))} {...props} />
  );
}
