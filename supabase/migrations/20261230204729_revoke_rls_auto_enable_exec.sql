-- Remove default public/anon/authenticated EXECUTE on Supabase-managed SECURITY DEFINER helper
revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
